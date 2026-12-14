/*
 * Keyview: report layer and key state to the host over a raw USB HID interface.
 * USB only. There is no Bluetooth path, so key positions never leave the cable.
 *
 * Report layout (32 bytes, keyboard to host, unused bytes 0):
 *   byte 0 = 'K' (0x4B), byte 1 = version 1, byte 2 = type
 *   type 1 layer: bytes 3..6 layer bitmask (uint32 LE), byte 7 highest layer
 *   type 2 key:   byte 3 position 0..33, byte 4 pressed (1) or released (0),
 *                 bytes 5..8 layer bitmask (uint32 LE), byte 9 highest layer
 *
 * Event listeners queue reports. One work item sends one report per run and
 * is resubmitted by the USB "IN done" callback, so the system workqueue never
 * waits for the host. A full queue drops the report. Any drop, a failed
 * write, or a USB host becoming ready schedules a resync: one layer report,
 * then one key report per position with its current state. The work retries
 * every second while a resync waits for a host. A resync step runs only
 * when the queue is empty.
 */

#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <zephyr/device.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/spinlock.h>
#include <zephyr/usb/usb_device.h>
#include <zephyr/usb/class/usb_hid.h>
#include <zephyr/logging/log.h>
#include <zephyr/drivers/hwinfo.h>

#include <zmk/event_manager.h>
#include <zmk/events/layer_state_changed.h>
#include <zmk/events/position_state_changed.h>
#include <zmk/events/usb_conn_state_changed.h>
#include <zmk/keymap.h>
#include <zmk/usb.h>

LOG_MODULE_DECLARE(zmk, CONFIG_ZMK_LOG_LEVEL);

#define KEYVIEW_MAGIC 0x4B
#define KEYVIEW_VERSION 1
#define KEYVIEW_TYPE_LAYER 1
#define KEYVIEW_TYPE_KEY 2
#define KEYVIEW_KEY_COUNT 34
#define KEYVIEW_REPORT_SIZE 32
#define KEYVIEW_QUEUE_DEPTH 32
#define KEYVIEW_STALL_MS 100
#define KEYVIEW_RETRY_MS 1000

#define KEYVIEW_USAGE_PAGE_LO 0x60
#define KEYVIEW_USAGE_PAGE_HI 0xFF
#define KEYVIEW_USAGE 0x61

static const uint8_t keyview_report_desc[] = {
    HID_ITEM(HID_ITEM_TAG_USAGE_PAGE, HID_ITEM_TYPE_GLOBAL, 2),
    KEYVIEW_USAGE_PAGE_LO,
    KEYVIEW_USAGE_PAGE_HI,
    HID_USAGE(KEYVIEW_USAGE),
    HID_COLLECTION(HID_COLLECTION_APPLICATION),
    HID_LOGICAL_MIN8(0x00),
    HID_LOGICAL_MAX16(0xFF, 0x00),
    HID_REPORT_SIZE(8),
    HID_REPORT_COUNT(KEYVIEW_REPORT_SIZE),
    HID_USAGE(0x62),
    HID_INPUT(0x02), /* data, variable, absolute */
    HID_END_COLLECTION,
};

struct keyview_report {
    uint8_t data[KEYVIEW_REPORT_SIZE];
};

K_MSGQ_DEFINE(keyview_queue, sizeof(struct keyview_report), KEYVIEW_QUEUE_DEPTH, 1);

static const struct device *keyview_dev;
static struct k_spinlock keyview_lock;
/* All fields below are guarded by keyview_lock. */
static uint64_t keyview_pressed;     /* bit n set while position n is down */
static bool keyview_resync_pending;
static uint8_t keyview_resync_step;  /* 0 = layer report, 1..34 = position step-1 */
static bool keyview_busy;            /* a report is in flight on the endpoint */
static int64_t keyview_busy_since;
static uint32_t keyview_dropped;

/* DMA reads this buffer after the call returns. Only one send is in flight. */
static uint8_t keyview_tx[KEYVIEW_REPORT_SIZE];

static void keyview_send_work_cb(struct k_work *work);
static K_WORK_DELAYABLE_DEFINE(keyview_send_work, keyview_send_work_cb);

static void keyview_in_ready_cb(const struct device *dev) {
    k_spinlock_key_t key = k_spin_lock(&keyview_lock);
    keyview_busy = false;
    k_spin_unlock(&keyview_lock, key);
    k_work_reschedule(&keyview_send_work, K_NO_WAIT);
}

static const struct hid_ops keyview_ops = {
    .int_in_ready = keyview_in_ready_cb,
};

static void keyview_fill_layer(struct keyview_report *r) {
    memset(r, 0, sizeof(*r));
    r->data[0] = KEYVIEW_MAGIC;
    r->data[1] = KEYVIEW_VERSION;
    r->data[2] = KEYVIEW_TYPE_LAYER;
    sys_put_le32(zmk_keymap_layer_state(), &r->data[3]);
    r->data[7] = zmk_keymap_highest_layer_active();
}

static void keyview_fill_key(struct keyview_report *r, uint8_t pos, bool pressed) {
    memset(r, 0, sizeof(*r));
    r->data[0] = KEYVIEW_MAGIC;
    r->data[1] = KEYVIEW_VERSION;
    r->data[2] = KEYVIEW_TYPE_KEY;
    r->data[3] = pos;
    r->data[4] = pressed ? 1 : 0;
    sys_put_le32(zmk_keymap_layer_state(), &r->data[5]);
    r->data[9] = zmk_keymap_highest_layer_active();
}

static void keyview_request_resync_locked(void) {
    keyview_resync_pending = true;
    keyview_resync_step = 0;
}

/* Build the next resync report: layer state, then each position as it is now. */
static bool keyview_next_resync(struct keyview_report *r) {
    k_spinlock_key_t key = k_spin_lock(&keyview_lock);
    bool found = false;

    while (keyview_resync_pending && !found) {
        uint8_t step = keyview_resync_step++;
        if (step == 0) {
            found = true;
            keyview_fill_layer(r);
        } else if (step <= KEYVIEW_KEY_COUNT) {
            uint8_t pos = step - 1;
            found = true;
            keyview_fill_key(r, pos, (keyview_pressed & BIT64(pos)) != 0);
        }
        if (keyview_resync_step > KEYVIEW_KEY_COUNT) {
            keyview_resync_pending = false;
        }
    }

    k_spin_unlock(&keyview_lock, key);
    return found;
}

static void keyview_send_work_cb(struct k_work *work) {
    struct keyview_report report;
    k_spinlock_key_t key = k_spin_lock(&keyview_lock);

    if (keyview_busy && (k_uptime_get() - keyview_busy_since) > KEYVIEW_STALL_MS) {
        keyview_busy = false; // The host did not take the last report. Move on.
        LOG_WRN("keyview: stall");
        keyview_request_resync_locked();
    }
    bool busy = keyview_busy;
    k_spin_unlock(&keyview_lock, key);

    if (busy) {
        // The IN done callback resubmits this work. The timer covers a lost callback.
        k_work_reschedule(&keyview_send_work, K_MSEC(KEYVIEW_STALL_MS));
        return;
    }

    if (!zmk_usb_is_hid_ready()) {
        bool discarded = false;
        while (k_msgq_get(&keyview_queue, &report, K_NO_WAIT) == 0) {
            discarded = true;
        }
        if (discarded) {
            key = k_spin_lock(&keyview_lock);
            keyview_request_resync_locked();
            k_spin_unlock(&keyview_lock, key);
        }
        // Retry while a resync waits for a host. The USB event also wakes this work.
        key = k_spin_lock(&keyview_lock);
        bool pending = keyview_resync_pending;
        k_spin_unlock(&keyview_lock, key);
        if (pending) {
            k_work_reschedule(&keyview_send_work, K_MSEC(KEYVIEW_RETRY_MS));
        }
        return;
    }

    if (k_msgq_get(&keyview_queue, &report, K_NO_WAIT) != 0 && !keyview_next_resync(&report)) {
        return;
    }

    memcpy(keyview_tx, report.data, sizeof(keyview_tx));
    key = k_spin_lock(&keyview_lock);
    keyview_busy = true;
    keyview_busy_since = k_uptime_get();
    k_spin_unlock(&keyview_lock, key);

    LOG_INF("keyview: send type=%u b3=%u b4=%u", keyview_tx[2], keyview_tx[3], keyview_tx[4]);
    int err = hid_int_ep_write(keyview_dev, keyview_tx, sizeof(keyview_tx), NULL);
    LOG_INF("keyview: write err=%d", err);
    if (err != 0) {
        key = k_spin_lock(&keyview_lock);
        keyview_busy = false;
        keyview_request_resync_locked();
        k_spin_unlock(&keyview_lock, key);
        k_work_reschedule(&keyview_send_work, K_MSEC(KEYVIEW_RETRY_MS));
    }
}

static void keyview_enqueue(const struct keyview_report *report) {
    if (!IS_ENABLED(CONFIG_KEYVIEW_SEND)) {
        return;
    }
    if (k_msgq_put(&keyview_queue, report, K_NO_WAIT) != 0) {
        k_spinlock_key_t key = k_spin_lock(&keyview_lock);
        keyview_dropped++;
        keyview_request_resync_locked();
        k_spin_unlock(&keyview_lock, key);
    }
    k_work_reschedule(&keyview_send_work, K_NO_WAIT);
}

static int keyview_listener(const zmk_event_t *eh) {
    struct keyview_report report;

    const struct zmk_usb_conn_state_changed *usb = as_zmk_usb_conn_state_changed(eh);
    if (usb != NULL) {
        if (IS_ENABLED(CONFIG_KEYVIEW_SEND) && usb->conn_state == ZMK_USB_CONN_HID) {
            // A host just became ready. It knows nothing yet, so send the full state.
            k_spinlock_key_t key = k_spin_lock(&keyview_lock);
            keyview_request_resync_locked();
            k_spin_unlock(&keyview_lock, key);
            k_work_reschedule(&keyview_send_work, K_NO_WAIT);
        }
        return ZMK_EV_EVENT_BUBBLE;
    }

    if (as_zmk_layer_state_changed(eh) != NULL) {
        keyview_fill_layer(&report);
        keyview_enqueue(&report);
        return ZMK_EV_EVENT_BUBBLE;
    }

    const struct zmk_position_state_changed *pos = as_zmk_position_state_changed(eh);
    if (pos != NULL && pos->position < KEYVIEW_KEY_COUNT) {
        k_spinlock_key_t key = k_spin_lock(&keyview_lock);
        if (pos->state) {
            keyview_pressed |= BIT64(pos->position);
        } else {
            keyview_pressed &= ~BIT64(pos->position);
        }
        k_spin_unlock(&keyview_lock, key);

        keyview_fill_key(&report, (uint8_t)pos->position, pos->state);
        keyview_enqueue(&report);
    }

    return ZMK_EV_EVENT_BUBBLE;
}

ZMK_LISTENER(keyview, keyview_listener);
ZMK_SUBSCRIPTION(keyview, zmk_layer_state_changed);
ZMK_SUBSCRIPTION(keyview, zmk_position_state_changed);
ZMK_SUBSCRIPTION(keyview, zmk_usb_conn_state_changed);

static int keyview_init(void) {
    uint32_t cause = 0;
    int herr = hwinfo_get_reset_cause(&cause);
    LOG_INF("keyview: init, reset cause=0x%08x err=%d", cause, herr);
    (void)hwinfo_clear_reset_cause();
    keyview_dev = device_get_binding("HID_1");
    if (keyview_dev == NULL) {
        LOG_ERR("keyview: HID_1 device not found");
        return -EINVAL;
    }
    usb_hid_register_device(keyview_dev, keyview_report_desc, sizeof(keyview_report_desc),
                            &keyview_ops);
    return usb_hid_init(keyview_dev);
}

SYS_INIT(keyview_init, APPLICATION, CONFIG_APPLICATION_INIT_PRIORITY);
