/*
 * Keyview: report layer and key state to the Mac over a custom Bluetooth GATT service.
 *
 * Reports go only to the connection of the active Bluetooth profile, and only after that
 * host subscribed. The subscription needs an encrypted link, so only a bonded host can
 * read them. That host already receives every keystroke over the same link.
 *
 * Notification layout (20 bytes, unused bytes 0):
 *   byte 0 = 'K' (0x4B), byte 1 = version 1, byte 2 = type
 *   type 1 layer: bytes 3..6 layer bitmask (uint32 LE), byte 7 highest layer
 *   type 2 key:   byte 3 position 0..33, byte 4 pressed (1) or released (0),
 *                 bytes 5..8 layer bitmask (uint32 LE), byte 9 highest layer
 * 20 bytes fit the smallest Bluetooth packet (ATT MTU 23), so no MTU exchange is needed.
 *
 * Event listeners queue reports. One work item sends up to KEYVIEW_BURST notifications
 * per run, so several leave in one connection event. When the stack is out of buffers
 * the report is kept and sent again after the next "sent" callback or a short retry.
 * Any other failed send, a new subscription or a profile change schedules a resync:
 * one layer report, then one key report per position with its current state.
 */

#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/spinlock.h>
#include <zephyr/bluetooth/bluetooth.h>
#include <zephyr/bluetooth/conn.h>
#include <zephyr/bluetooth/gatt.h>
#include <zephyr/bluetooth/uuid.h>
#include <zephyr/logging/log.h>

#include <zmk/ble.h>
#include <zmk/event_manager.h>
#include <zmk/events/ble_active_profile_changed.h>
#include <zmk/events/layer_state_changed.h>
#include <zmk/events/position_state_changed.h>
#include <zmk/keymap.h>

LOG_MODULE_DECLARE(zmk, CONFIG_ZMK_LOG_LEVEL);

#define KEYVIEW_MAGIC 0x4B
#define KEYVIEW_VERSION 1
#define KEYVIEW_TYPE_LAYER 1
#define KEYVIEW_TYPE_KEY 2
#define KEYVIEW_KEY_COUNT 34
#define KEYVIEW_REPORT_SIZE 20
#define KEYVIEW_QUEUE_DEPTH 32
#define KEYVIEW_BURST 4
#define KEYVIEW_BUSY_RETRY_MS 20
#define KEYVIEW_RETRY_MS 1000

/* Service 186f08da-91c1-4a32-b750-1e4324668dab, report 6bb0444c-b736-4fb9-aa32-daf0c6e2041d */
static const struct bt_uuid_128 keyview_svc_uuid = BT_UUID_INIT_128(
    BT_UUID_128_ENCODE(0x186f08da, 0x91c1, 0x4a32, 0xb750, 0x1e4324668dab));
static const struct bt_uuid_128 keyview_chr_uuid = BT_UUID_INIT_128(
    BT_UUID_128_ENCODE(0x6bb0444c, 0xb736, 0x4fb9, 0xaa32, 0xdaf0c6e2041d));

struct keyview_report {
    uint8_t data[KEYVIEW_REPORT_SIZE];
};

K_MSGQ_DEFINE(keyview_queue, sizeof(struct keyview_report), KEYVIEW_QUEUE_DEPTH, 1);

static struct k_spinlock keyview_lock;
/* All fields below are guarded by keyview_lock. */
static uint64_t keyview_pressed;     /* bit n set while position n is down */
static bool keyview_resync_pending;
static uint8_t keyview_resync_step;  /* 0 = layer report, 1..34 = position step-1 */

/* Used only by the send work, which never runs twice at once. */
static struct keyview_report keyview_pending;
static bool keyview_has_pending;

static void keyview_send_work_cb(struct k_work *work);
static K_WORK_DELAYABLE_DEFINE(keyview_send_work, keyview_send_work_cb);

static void keyview_request_resync_locked(void) {
    keyview_resync_pending = true;
    keyview_resync_step = 0;
}

static void keyview_request_resync(void) {
    k_spinlock_key_t key = k_spin_lock(&keyview_lock);
    keyview_request_resync_locked();
    k_spin_unlock(&keyview_lock, key);
    k_work_reschedule(&keyview_send_work, K_NO_WAIT);
}

static void keyview_ccc_changed(const struct bt_gatt_attr *attr, uint16_t value) {
    // A host just subscribed. It knows nothing yet, so send the full state.
    if (value & BT_GATT_CCC_NOTIFY) {
        keyview_request_resync();
    }
}

BT_GATT_SERVICE_DEFINE(keyview_svc, BT_GATT_PRIMARY_SERVICE(&keyview_svc_uuid),
                       BT_GATT_CHARACTERISTIC(&keyview_chr_uuid.uuid, BT_GATT_CHRC_NOTIFY,
                                              BT_GATT_PERM_NONE, NULL, NULL, NULL),
                       BT_GATT_CCC(keyview_ccc_changed,
                                   BT_GATT_PERM_READ_ENCRYPT | BT_GATT_PERM_WRITE_ENCRYPT));

/* attrs[0] service, attrs[1] characteristic declaration, attrs[2] value, attrs[3] CCC */
#define KEYVIEW_VALUE_ATTR (&keyview_svc.attrs[2])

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

/* Build the next resync report: layer state, then each position as it is now. */
static bool keyview_next_resync(struct keyview_report *r) {
    k_spinlock_key_t key = k_spin_lock(&keyview_lock);
    bool found = false;

    if (keyview_resync_pending) {
        uint8_t step = keyview_resync_step++;
        found = true;
        if (step == 0) {
            keyview_fill_layer(r);
        } else {
            uint8_t pos = step - 1;
            keyview_fill_key(r, pos, (keyview_pressed & BIT64(pos)) != 0);
        }
        if (keyview_resync_step > KEYVIEW_KEY_COUNT) {
            keyview_resync_pending = false;
        }
    }

    k_spin_unlock(&keyview_lock, key);
    return found;
}

static void keyview_sent_cb(struct bt_conn *conn, void *user_data) {
    // A buffer is free again. Send whatever waits.
    k_work_reschedule(&keyview_send_work, K_NO_WAIT);
}

/* Drop queued reports. The host gets the full state again once it can listen. */
static void keyview_discard_queue(void) {
    struct keyview_report report;
    bool discarded = false;
    while (k_msgq_get(&keyview_queue, &report, K_NO_WAIT) == 0) {
        discarded = true;
    }
    keyview_has_pending = false;
    if (discarded) {
        k_spinlock_key_t key = k_spin_lock(&keyview_lock);
        keyview_request_resync_locked();
        k_spin_unlock(&keyview_lock, key);
    }
}

static void keyview_send_work_cb(struct k_work *work) {
    if (!zmk_ble_active_profile_is_connected()) {
        // The profile change or the next subscription starts a resync.
        keyview_discard_queue();
        return;
    }

    struct bt_conn *conn = zmk_ble_active_profile_conn();
    if (conn == NULL) {
        keyview_discard_queue();
        return;
    }

    if (!bt_gatt_is_subscribed(conn, KEYVIEW_VALUE_ATTR, BT_GATT_CCC_NOTIFY)) {
        // Nobody listens. The subscription callback starts a resync.
        keyview_discard_queue();
        bt_conn_unref(conn);
        return;
    }

    for (int sent = 0; sent < KEYVIEW_BURST; sent++) {
        if (!keyview_has_pending) {
            if (k_msgq_get(&keyview_queue, &keyview_pending, K_NO_WAIT) != 0 &&
                !keyview_next_resync(&keyview_pending)) {
                break; // Nothing left to send.
            }
            keyview_has_pending = true;
        }

        // The stack copies the data into its own buffer before this call returns.
        struct bt_gatt_notify_params params = {
            .attr = KEYVIEW_VALUE_ATTR,
            .data = keyview_pending.data,
            .len = sizeof(keyview_pending.data),
            .func = keyview_sent_cb,
        };
        int err = bt_gatt_notify_cb(conn, &params);

        if (err == -ENOMEM) {
            // Out of buffers. Keep the report. A sent callback or this timer sends it.
            k_work_reschedule(&keyview_send_work, K_MSEC(KEYVIEW_BUSY_RETRY_MS));
            break;
        }
        keyview_has_pending = false;
        if (err != 0) {
            // A dropped link or a refused send. Send the full state again later.
            LOG_DBG("keyview: notify failed %d", err);
            k_spinlock_key_t key = k_spin_lock(&keyview_lock);
            keyview_request_resync_locked();
            k_spin_unlock(&keyview_lock, key);
            k_work_reschedule(&keyview_send_work, K_MSEC(KEYVIEW_RETRY_MS));
            break;
        }
        if (sent == KEYVIEW_BURST - 1) {
            // More may wait. Let other work run first, then continue.
            k_work_reschedule(&keyview_send_work, K_NO_WAIT);
        }
    }

    bt_conn_unref(conn);
}

static void keyview_enqueue(const struct keyview_report *report) {
    if (k_msgq_put(&keyview_queue, report, K_NO_WAIT) != 0) {
        k_spinlock_key_t key = k_spin_lock(&keyview_lock);
        keyview_request_resync_locked();
        k_spin_unlock(&keyview_lock, key);
    }
    k_work_reschedule(&keyview_send_work, K_NO_WAIT);
}

static int keyview_listener(const zmk_event_t *eh) {
    struct keyview_report report;

    if (as_zmk_ble_active_profile_changed(eh) != NULL) {
        // Only the send work touches the queue's pending report, so just ask for a resync.
        keyview_request_resync();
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
ZMK_SUBSCRIPTION(keyview, zmk_ble_active_profile_changed);
ZMK_SUBSCRIPTION(keyview, zmk_layer_state_changed);
ZMK_SUBSCRIPTION(keyview, zmk_position_state_changed);
