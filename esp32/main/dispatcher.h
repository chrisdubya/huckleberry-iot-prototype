/* Press-to-event dispatcher: debounce, toggle state, queue, retry.
 * Port of src/huckdeck/dispatcher.py; see that file for the reasoning.
 *
 * The input layer calls dispatcher_press() with a button event; the
 * timestamp is captured there. Sends happen in dispatcher_process(), run
 * from its own task, with retries so a WiFi blip never loses or re-times
 * an event. Huckleberry owns the truth about running sessions: a toggle
 * press guesses start/stop for instant feedback, the consumer checks the
 * live timer before sending, and dispatcher_sync_remote() takes polled
 * changes so the LED follows sessions started elsewhere.
 *
 * The bottle button opens a short adjust step instead of logging straight
 * away (see dispatcher_set_bottle): the sleep button takes a step off the
 * amount, the nursing button adds one, and it logs on a second bottle press,
 * on any diaper press, or once the window passes without a press.
 */
#pragma once

#include <stdbool.h>

#include "events.h"

#define DISPATCHER_RETRIES 3
#define DISPATCHER_BACKOFF_BASE_SECONDS 2 /* 2s, 4s, 8s */

void dispatcher_init(double debounce_seconds, status_cb_t on_event);
/* Bottle adjust step: starting amount, its units (for display), the step, and how long
 * the window stays open after the last press. adjust_seconds 0 (the default) logs the
 * configured amount on the first press. `units` must outlive the dispatcher. */
void dispatcher_set_bottle(double amount, const char *units, double step, double adjust_seconds);
/* Input side: resolve toggles, enqueue. Safe from any task. */
void dispatcher_press(button_event_t event);
/* Network side: log a bottle whose adjust window has run out, then send every queued
 * event (with retries); returns when the queue is empty. */
void dispatcher_process(void);
/* Called when the server's timer state is seen to change (poll task). */
void dispatcher_sync_remote(session_kind_t kind, bool active);
bool dispatcher_sleep_active(void);
bool dispatcher_nursing_active(void);
bool dispatcher_idle(void);
/* True while a bottle press is waiting for its amount. */
bool dispatcher_adjusting(void);
