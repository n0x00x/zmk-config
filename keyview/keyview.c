/*
 * Keyview: report layer and key state to the host as Raw HID reports.
 *
 * Report layout (32 bytes, keyboard to host, unused bytes 0):
 *   byte 0 = 'K' (0x4B), byte 1 = version 1, byte 2 = type
 *   type 1 layer: bytes 3..6 layer bitmask (uint32 LE), byte 7 highest layer
 *   type 2 key:   byte 3 position 0..33, byte 4 pressed (1) or released (0),
 *                 bytes 5..8 layer bitmask (uint32 LE), byte 9 highest layer
 *
 * Reports are queued from the event listeners and sent from the system
 * workqueue, because the USB send can wait for the host and a key event
 * must never wait for it. A full queue drops the report and counts it.
 */

#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/logging/log.h>

#include <zmk/event_manager.h>
#include <zmk/events/layer_state_changed.h>
#include <zmk/events/position_state_changed.h>
#include <zmk/keymap.h>
#include <zmk/usb.h>

#include <raw_hid/events.h>

LOG_MODULE_DECLARE(zmk, CONFIG_ZMK_LOG_LEVEL);

#define KEYVIEW_MAGIC 0x4B
#define KEYVIEW_VERSION 1
#define KEYVIEW_TYPE_LAYER 1
#define KEYVIEW_TYPE_KEY 2
#define KEYVIEW_KEY_COUNT 34
#define KEYVIEW_QUEUE_DEPTH 32

struct keyview_report {
    uint8_t data[CONFIG_RAW_HID_REPORT_SIZE];
};

BUILD_ASSERT(CONFIG_RAW_HID_REPORT_SIZE >= 10, "keyview needs reports of at least 10 bytes");

K_MSGQ_DEFINE(keyview_queue, sizeof(struct keyview_report), KEYVIEW_QUEUE_DEPTH, 1);

static uint32_t keyview_dropped;

static void keyview_send_work_cb(struct k_work *work) {
    struct keyview_report report;

    while (k_msgq_get(&keyview_queue, &report, K_NO_WAIT) == 0) {
        if (!zmk_usb_is_hid_ready()) {
            continue; // No USB host to read it. Discard.
        }
        raise_raw_hid_sent_event(
            (struct raw_hid_sent_event){.data = report.data, .length = sizeof(report.data)});
    }
}

static K_WORK_DEFINE(keyview_send_work, keyview_send_work_cb);

static void keyview_enqueue(const struct keyview_report *report) {
    if (k_msgq_put(&keyview_queue, report, K_NO_WAIT) != 0) {
        keyview_dropped++;
        return;
    }
    k_work_submit(&keyview_send_work);
}

static void keyview_fill_header(struct keyview_report *report, uint8_t type) {
    memset(report, 0, sizeof(*report));
    report->data[0] = KEYVIEW_MAGIC;
    report->data[1] = KEYVIEW_VERSION;
    report->data[2] = type;
}

static int keyview_listener(const zmk_event_t *eh) {
    struct keyview_report report;

    if (as_zmk_layer_state_changed(eh) != NULL) {
        keyview_fill_header(&report, KEYVIEW_TYPE_LAYER);
        sys_put_le32(zmk_keymap_layer_state(), &report.data[3]);
        report.data[7] = zmk_keymap_highest_layer_active();
        keyview_enqueue(&report);
        return ZMK_EV_EVENT_BUBBLE;
    }

    const struct zmk_position_state_changed *pos = as_zmk_position_state_changed(eh);
    if (pos != NULL) {
        if (pos->position >= KEYVIEW_KEY_COUNT) {
            return ZMK_EV_EVENT_BUBBLE;
        }
        keyview_fill_header(&report, KEYVIEW_TYPE_KEY);
        report.data[3] = (uint8_t)pos->position;
        report.data[4] = pos->state ? 1 : 0;
        sys_put_le32(zmk_keymap_layer_state(), &report.data[5]);
        report.data[9] = zmk_keymap_highest_layer_active();
        keyview_enqueue(&report);
    }

    return ZMK_EV_EVENT_BUBBLE;
}

ZMK_LISTENER(keyview, keyview_listener);
ZMK_SUBSCRIPTION(keyview, zmk_layer_state_changed);
ZMK_SUBSCRIPTION(keyview, zmk_position_state_changed);
