/* test_fgcap_trigger.c - Standalone pure C11 unit tests for fgcap_trigger.h */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "fgcap_trigger.h"

#define NS_PER_MS 1000000ull

typedef struct {
    int present;
    int calls;
} MockFileCtx;

static int mock_file_exists(const char *path, void *ctx)
{
    (void)path;
    MockFileCtx *m = (MockFileCtx *)ctx;
    m->calls++;
    return m->present ? 1 : 0;
}

static void test_parse_u64(void)
{
    assert(fgcap_parse_u64(NULL, 42) == 42);
    assert(fgcap_parse_u64("", 42) == 42);
    assert(fgcap_parse_u64("0", 42) == 0);
    assert(fgcap_parse_u64("1", 42) == 1);
    assert(fgcap_parse_u64("123456789012345", 42) == 123456789012345ull);
    assert(fgcap_parse_u64("18446744073709551615", 42) == UINT64_MAX);

    /* Reject negative, signed, whitespace, non-numeric junk, and overflow */
    assert(fgcap_parse_u64("-1", 8) == 8);
    assert(fgcap_parse_u64("-0", 8) == 8);
    assert(fgcap_parse_u64("+5", 8) == 8);
    assert(fgcap_parse_u64(" 5", 8) == 8);
    assert(fgcap_parse_u64("5 ", 8) == 8);
    assert(fgcap_parse_u64("12abc", 8) == 8);
    assert(fgcap_parse_u64("abc", 8) == 8);
    assert(fgcap_parse_u64("0x10", 8) == 8);
    assert(fgcap_parse_u64("18446744073709551616", 8) == 8);
    assert(fgcap_parse_u64("99999999999999999999999999999", 8) == 8);
}

static void test_immediate_mode(void)
{
    FgcapTriggerConfig cfg = fgcap_trigger_default_config();
    cfg.max_captures = 3;
    FgcapTriggerState st;
    fgcap_trigger_init(&st, &cfg);

    assert(strcmp(fgcap_trigger_mode(&st), "immediate") == 0);

    FgcapTriggerStep s = fgcap_trigger_step(&st, 1000 * NS_PER_MS);
    assert(s.relseq == 1 && s.elapsed_ms == 0);
    assert(s.should_capture == 1 && s.ev_fired == 1 && s.ev_max_reached == 0 && s.waiting == 0);
    assert(fgcap_trigger_commit_capture(&st) == 1);

    s = fgcap_trigger_step(&st, 1016 * NS_PER_MS);
    assert(s.relseq == 2 && s.elapsed_ms == 16);
    assert(s.should_capture == 1 && s.ev_fired == 0 && s.ev_max_reached == 0);
    assert(fgcap_trigger_commit_capture(&st) == 2);

    s = fgcap_trigger_step(&st, 1033 * NS_PER_MS);
    assert(s.relseq == 3 && s.elapsed_ms == 33);
    assert(s.should_capture == 1 && s.ev_fired == 0 && s.ev_max_reached == 0);
    assert(fgcap_trigger_commit_capture(&st) == 3);

    /* Max reached fires once */
    s = fgcap_trigger_step(&st, 1050 * NS_PER_MS);
    assert(s.relseq == 4);
    assert(s.should_capture == 0 && s.ev_fired == 0 && s.ev_max_reached == 1);

    s = fgcap_trigger_step(&st, 1066 * NS_PER_MS);
    assert(s.relseq == 5);
    assert(s.should_capture == 0 && s.ev_fired == 0 && s.ev_max_reached == 0);
}

static void test_seq_window(void)
{
    FgcapTriggerConfig cfg = fgcap_trigger_default_config();
    cfg.start_seq = 4;
    cfg.max_captures = 2;
    FgcapTriggerState st;
    fgcap_trigger_init(&st, &cfg);

    assert(strcmp(fgcap_trigger_mode(&st), "seq") == 0);

    for (uint64_t i = 1; i <= 3; i++) {
        FgcapTriggerStep s = fgcap_trigger_step(&st, i * 10 * NS_PER_MS);
        assert(s.relseq == i);
        assert(s.should_capture == 0 && s.ev_fired == 0 && s.waiting == 1);
    }

    FgcapTriggerStep s4 = fgcap_trigger_step(&st, 40 * NS_PER_MS);
    assert(s4.relseq == 4 && s4.should_capture == 1 && s4.ev_fired == 1 && s4.waiting == 0);
    assert(fgcap_trigger_commit_capture(&st) == 1);

    FgcapTriggerStep s5 = fgcap_trigger_step(&st, 50 * NS_PER_MS);
    assert(s5.relseq == 5 && s5.should_capture == 1 && s5.ev_fired == 0);
    assert(fgcap_trigger_commit_capture(&st) == 2);

    FgcapTriggerStep s6 = fgcap_trigger_step(&st, 60 * NS_PER_MS);
    assert(s6.relseq == 6 && s6.should_capture == 0 && s6.ev_max_reached == 1);
}

static void test_time_window(void)
{
    /* Standard time window + now_ns < t0_ns guard */
    FgcapTriggerConfig cfg = fgcap_trigger_default_config();
    cfg.start_ms = 500;
    cfg.max_captures = 2;
    FgcapTriggerState st;
    fgcap_trigger_init(&st, &cfg);

    assert(strcmp(fgcap_trigger_mode(&st), "time") == 0);

    uint64_t t0 = 10000ull * NS_PER_MS;
    FgcapTriggerStep s = fgcap_trigger_step(&st, t0);
    assert(s.relseq == 1 && s.elapsed_ms == 0 && s.should_capture == 0 && s.waiting == 1);

    /* Clock goes backwards relative to t0_ns: must clamp elapsed_ms to 0, no underflow! */
    s = fgcap_trigger_step(&st, t0 - 5000ull * NS_PER_MS);
    assert(s.relseq == 2 && s.elapsed_ms == 0 && s.should_capture == 0 && s.waiting == 1);

    /* Just before threshold */
    s = fgcap_trigger_step(&st, t0 + 499ull * NS_PER_MS + 999999ull);
    assert(s.relseq == 3 && s.elapsed_ms == 499 && s.should_capture == 0 && s.waiting == 1);

    /* Exact threshold */
    s = fgcap_trigger_step(&st, t0 + 500ull * NS_PER_MS);
    assert(s.relseq == 4 && s.elapsed_ms == 500 && s.should_capture == 1 && s.ev_fired == 1);
    assert(fgcap_trigger_commit_capture(&st) == 1);

    s = fgcap_trigger_step(&st, t0 + 520ull * NS_PER_MS);
    assert(s.relseq == 5 && s.elapsed_ms == 520 && s.should_capture == 1 && s.ev_fired == 0);
    assert(fgcap_trigger_commit_capture(&st) == 2);

    /* Large start_ms must not overflow (no start_ms * 1000000 multiplication) */
    FgcapTriggerConfig huge = fgcap_trigger_default_config();
    huge.start_ms = UINT64_MAX / 2;
    huge.max_captures = 1;
    FgcapTriggerState hst;
    fgcap_trigger_init(&hst, &huge);

    s = fgcap_trigger_step(&hst, 0); /* also tests t0_ns == 0 latching */
    assert(s.elapsed_ms == 0 && s.should_capture == 0 && s.waiting == 1);
    s = fgcap_trigger_step(&hst, 100000ull * NS_PER_MS);
    assert(s.elapsed_ms == 100000ull && s.should_capture == 0 && s.waiting == 1);
}

static void test_seq_and_time(void)
{
    /* Case A: seq met before time */
    FgcapTriggerConfig cfg = fgcap_trigger_default_config();
    cfg.start_seq = 2;
    cfg.start_ms = 200;
    cfg.max_captures = 2;
    FgcapTriggerState st;
    fgcap_trigger_init(&st, &cfg);

    assert(strcmp(fgcap_trigger_mode(&st), "seq+time") == 0);

    uint64_t t0 = 5000ull * NS_PER_MS;
    FgcapTriggerStep s = fgcap_trigger_step(&st, t0);
    assert(!s.should_capture && s.waiting);
    s = fgcap_trigger_step(&st, t0 + 100ull * NS_PER_MS); /* seq=2 OK, time=100 < 200 */
    assert(!s.should_capture && s.waiting);
    s = fgcap_trigger_step(&st, t0 + 200ull * NS_PER_MS); /* seq=3 OK, time=200 OK */
    assert(s.should_capture && s.ev_fired);
    assert(fgcap_trigger_commit_capture(&st) == 1);

    /* Case B: time met before seq */
    cfg.start_seq = 3;
    cfg.start_ms = 50;
    fgcap_trigger_init(&st, &cfg);
    s = fgcap_trigger_step(&st, t0);
    assert(!s.should_capture && s.waiting);
    s = fgcap_trigger_step(&st, t0 + 100ull * NS_PER_MS); /* seq=2 < 3, time=100 OK */
    assert(!s.should_capture && s.waiting);
    s = fgcap_trigger_step(&st, t0 + 110ull * NS_PER_MS); /* seq=3 OK, time=110 OK */
    assert(s.should_capture && s.ev_fired);
}

static void test_sentinel_file_mocked(void)
{
    MockFileCtx mctx = { .present = 0, .calls = 0 };
    FgcapTriggerConfig cfg = fgcap_trigger_default_config();
    cfg.trigger_file = "/fake/sentinel.flag";
    cfg.max_captures = 3;
    cfg.file_exists_fn = mock_file_exists;
    cfg.file_exists_ctx = &mctx;

    FgcapTriggerState st;
    fgcap_trigger_init(&st, &cfg);
    assert(strcmp(fgcap_trigger_mode(&st), "file") == 0);

    /* Absent: polls each frame */
    FgcapTriggerStep s = fgcap_trigger_step(&st, 100 * NS_PER_MS);
    assert(!s.should_capture && s.waiting && mctx.calls == 1);
    s = fgcap_trigger_step(&st, 116 * NS_PER_MS);
    assert(!s.should_capture && s.waiting && mctx.calls == 2);

    /* Present: polls once, latches permanently, fires */
    mctx.present = 1;
    s = fgcap_trigger_step(&st, 132 * NS_PER_MS);
    assert(s.should_capture && s.ev_fired && mctx.calls == 3 && st.file_latched == 1);
    assert(fgcap_trigger_commit_capture(&st) == 1);

    /* Delete file after latch: MUST NEVER poll again and MUST still capture! */
    mctx.present = 0;
    s = fgcap_trigger_step(&st, 148 * NS_PER_MS);
    assert(s.should_capture && !s.ev_fired && mctx.calls == 3);
    assert(fgcap_trigger_commit_capture(&st) == 2);

    s = fgcap_trigger_step(&st, 164 * NS_PER_MS);
    assert(s.should_capture && !s.ev_fired && mctx.calls == 3);
    assert(fgcap_trigger_commit_capture(&st) == 3);

    /* Max reached: still zero extra polls */
    s = fgcap_trigger_step(&st, 180 * NS_PER_MS);
    assert(!s.should_capture && s.ev_max_reached && mctx.calls == 3);
}

static void test_sentinel_file_real_tmp(void)
{
    /* The test runner supplies a private working directory. */
    const char *path = "fgcap_trigger_test.flag";
    FgcapTriggerConfig cfg = fgcap_trigger_default_config();
    cfg.trigger_file = path;
    cfg.max_captures = 2;
    cfg.file_exists_fn = NULL; /* exercise ISO C fopen fallback */

    FgcapTriggerState st;
    fgcap_trigger_init(&st, &cfg);
    assert(strcmp(fgcap_trigger_mode(&st), "file") == 0);

    FgcapTriggerStep s = fgcap_trigger_step(&st, 10 * NS_PER_MS);
    assert(!s.should_capture && s.waiting && !st.file_latched);

    /* Create private sentinel file */
    FILE *f = fopen(path, "wbx");
    assert(f != NULL);
    fputc('1', f);
    fclose(f);

    s = fgcap_trigger_step(&st, 20 * NS_PER_MS);
    assert(s.should_capture && s.ev_fired && st.file_latched == 1);
    assert(fgcap_trigger_commit_capture(&st) == 1);

    /* Delete real file: latched state must persist */
    assert(remove(path) == 0);

    s = fgcap_trigger_step(&st, 30 * NS_PER_MS);
    assert(s.should_capture && !s.ev_fired && st.file_latched == 1);
    assert(fgcap_trigger_commit_capture(&st) == 2);

    s = fgcap_trigger_step(&st, 40 * NS_PER_MS);
    assert(!s.should_capture && s.ev_max_reached == 1);
}

static void test_sentinel_plus_window(void)
{
    MockFileCtx mctx = { .present = 1, .calls = 0 };
    FgcapTriggerConfig cfg = fgcap_trigger_default_config();
    cfg.trigger_file = "/fake/go";
    cfg.start_seq = 4;
    cfg.start_ms = 100;
    cfg.max_captures = 2;
    cfg.file_exists_fn = mock_file_exists;
    cfg.file_exists_ctx = &mctx;

    FgcapTriggerState st;
    fgcap_trigger_init(&st, &cfg);
    assert(strcmp(fgcap_trigger_mode(&st), "file+window") == 0);

    /* Frame 1: file is present -> latches on call 1, but seq/time not met yet */
    uint64_t t0 = 1000 * NS_PER_MS;
    FgcapTriggerStep s = fgcap_trigger_step(&st, t0);
    assert(!s.should_capture && s.waiting && st.file_latched == 1 && mctx.calls == 1);

    /* Remove file before window opens; latch must persist without re-polling */
    mctx.present = 0;
    s = fgcap_trigger_step(&st, t0 + 50 * NS_PER_MS);
    assert(!s.should_capture && s.waiting && mctx.calls == 1);
    s = fgcap_trigger_step(&st, t0 + 120 * NS_PER_MS); /* seq=3 < 4 */
    assert(!s.should_capture && s.waiting && mctx.calls == 1);
    s = fgcap_trigger_step(&st, t0 + 130 * NS_PER_MS); /* seq=4, ms=130, latched=1 -> fire! */
    assert(s.should_capture && s.ev_fired && mctx.calls == 1);
    assert(fgcap_trigger_commit_capture(&st) == 1);

    /* Also verify file + time-only gives "file+window" */
    cfg.start_seq = 0;
    cfg.start_ms = 50;
    fgcap_trigger_init(&st, &cfg);
    assert(strcmp(fgcap_trigger_mode(&st), "file+window") == 0);
}

static void test_stride(void)
{
    /* Stride 0 clamped to 1 */
    FgcapTriggerConfig cfg0 = fgcap_trigger_default_config();
    cfg0.stride = 0;
    cfg0.max_captures = 2;
    FgcapTriggerState st0;
    fgcap_trigger_init(&st0, &cfg0);
    assert(st0.cfg.stride == 1);

    /* Stride 2 starting at relseq=3: captures on 3, 5, 7 */
    FgcapTriggerConfig cfg2 = fgcap_trigger_default_config();
    cfg2.start_seq = 3;
    cfg2.stride = 2;
    cfg2.max_captures = 3;
    FgcapTriggerState st2;
    fgcap_trigger_init(&st2, &cfg2);

    int captured_relseqs[3];
    int ncap = 0;
    for (uint64_t i = 1; i <= 8; i++) {
        FgcapTriggerStep s = fgcap_trigger_step(&st2, i * 16 * NS_PER_MS);
        if (i == 3) assert(s.ev_fired == 1 && s.should_capture == 1);
        if (s.should_capture) {
            assert(ncap < 3);
            captured_relseqs[ncap++] = (int)s.relseq;
            fgcap_trigger_commit_capture(&st2);
        }
        if (i == 8) assert(s.ev_max_reached == 1);
    }
    assert(ncap == 3);
    assert(captured_relseqs[0] == 3);
    assert(captured_relseqs[1] == 5);
    assert(captured_relseqs[2] == 7);

    /* Stride 3 with file latching at relseq=5: captures on 5, 8, 11 */
    MockFileCtx mctx = { .present = 0, .calls = 0 };
    FgcapTriggerConfig cfg3 = fgcap_trigger_default_config();
    cfg3.trigger_file = "/fake/s3";
    cfg3.stride = 3;
    cfg3.max_captures = 3;
    cfg3.file_exists_fn = mock_file_exists;
    cfg3.file_exists_ctx = &mctx;
    FgcapTriggerState st3;
    fgcap_trigger_init(&st3, &cfg3);

    ncap = 0;
    for (uint64_t i = 1; i <= 12; i++) {
        if (i == 5) mctx.present = 1;
        if (i == 6) mctx.present = 0;
        FgcapTriggerStep s = fgcap_trigger_step(&st3, i * 16 * NS_PER_MS);
        if (i == 5) assert(s.ev_fired == 1 && s.should_capture == 1);
        if (s.should_capture) {
            assert(ncap < 3);
            captured_relseqs[ncap++] = (int)s.relseq;
            fgcap_trigger_commit_capture(&st3);
        }
        if (i == 12) assert(s.ev_max_reached == 1);
    }
    assert(ncap == 3);
    assert(captured_relseqs[0] == 5);
    assert(captured_relseqs[1] == 8);
    assert(captured_relseqs[2] == 11);
    assert(mctx.calls == 5); /* polled only frames 1..5 */
}

static void test_max_captures_zero_and_oneshot(void)
{
    MockFileCtx mctx = { .present = 1, .calls = 0 };
    FgcapTriggerConfig cfg = fgcap_trigger_default_config();
    cfg.max_captures = 0;
    cfg.trigger_file = "/fake/never_poll";
    cfg.file_exists_fn = mock_file_exists;
    cfg.file_exists_ctx = &mctx;

    FgcapTriggerState st;
    fgcap_trigger_init(&st, &cfg);

    FgcapTriggerStep s = fgcap_trigger_step(&st, 100 * NS_PER_MS);
    assert(s.should_capture == 0 && s.ev_fired == 0 && s.ev_max_reached == 1);
    assert(mctx.calls == 0); /* ZERO filesystem polling when max_captures == 0! */

    s = fgcap_trigger_step(&st, 116 * NS_PER_MS);
    assert(s.should_capture == 0 && s.ev_fired == 0 && s.ev_max_reached == 0);
    assert(mctx.calls == 0);
}

static void test_failed_capture_preserves_budget(void)
{
    FgcapTriggerConfig cfg = fgcap_trigger_default_config();
    cfg.max_captures = 2;
    cfg.stride = 1;
    FgcapTriggerState st;
    fgcap_trigger_init(&st, &cfg);

    /* Frame 1: fires, should_capture=1, simulate RINGFULL -> do NOT commit */
    FgcapTriggerStep s = fgcap_trigger_step(&st, 10 * NS_PER_MS);
    assert(s.should_capture == 1 && s.ev_fired == 1);
    assert(st.captures == 0);

    /* Frame 2: should_capture=1, simulate BUFALLOC -> do NOT commit */
    s = fgcap_trigger_step(&st, 20 * NS_PER_MS);
    assert(s.should_capture == 1 && s.ev_fired == 0);
    assert(st.captures == 0);

    /* Frame 3: succeeds -> seq 1 */
    s = fgcap_trigger_step(&st, 30 * NS_PER_MS);
    assert(s.should_capture == 1);
    assert(fgcap_trigger_commit_capture(&st) == 1);

    /* Frame 4: succeeds -> seq 2 */
    s = fgcap_trigger_step(&st, 40 * NS_PER_MS);
    assert(s.should_capture == 1);
    assert(fgcap_trigger_commit_capture(&st) == 2);

    /* Frame 5: now max reached */
    s = fgcap_trigger_step(&st, 50 * NS_PER_MS);
    assert(s.should_capture == 0 && s.ev_max_reached == 1);
}

static void test_drops_accounting(void)
{
    assert(fgcap_drops_total(NULL) == 0);

    FgcapDrops d;
    memset(&d, 0, sizeof(d));
    assert(fgcap_drops_total(&d) == 0);

    d.ringfull = 1;
    d.bufalloc = 2;
    d.subfull = 3;
    d.submit_err = 4;
    d.cb_reset = 5;
    d.mapfail = 6;
    assert(fgcap_drops_total(&d) == 21);
}

int main(void)
{
    test_parse_u64();
    test_immediate_mode();
    test_seq_window();
    test_time_window();
    test_seq_and_time();
    test_sentinel_file_mocked();
    test_sentinel_file_real_tmp();
    test_sentinel_plus_window();
    test_stride();
    test_max_captures_zero_and_oneshot();
    test_failed_capture_preserves_budget();
    test_drops_accounting();

    printf("ALL 12 fgcap_trigger unit test suites PASSED\n");
    return 0;
}
