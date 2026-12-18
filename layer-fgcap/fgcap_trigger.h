/* fgcap_trigger.h - Pure C11 trigger state machine and drop accounting for VK_LAYER_XESS_FGCAP.
 *
 * Strictly pure ISO C11 (zero Vulkan or POSIX-only headers) so it can be
 * unit-tested standalone and included directly by fgcap_layer.c.
 */
#ifndef FGCAP_TRIGGER_H
#define FGCAP_TRIGGER_H

#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef int (*FgcapFileExistsFn)(const char *path, void *ctx);

typedef struct {
    uint64_t start_seq;          /* XMX_FGCAP_START (default 0) */
    uint64_t start_ms;           /* XMX_FGCAP_START_MS (default 0) */
    uint64_t max_captures;       /* XMX_FGCAP_MAX (default 8; explicit 0 = capture nothing) */
    uint64_t stride;             /* XMX_FGCAP_STRIDE (default 1; values < 1 clamped to 1) */
    const char *trigger_file;    /* XMX_FGCAP_TRIGGER_FILE (NULL or "" = disabled) */
    FgcapFileExistsFn file_exists_fn;
    void *file_exists_ctx;
} FgcapTriggerConfig;

typedef struct {
    uint64_t ringfull;
    uint64_t bufalloc;
    uint64_t subfull;
    uint64_t submit_err;
    uint64_t cb_reset;
    uint64_t mapfail;
} FgcapDrops;

typedef struct {
    FgcapTriggerConfig cfg;
    uint64_t relseq;
    uint64_t captures;
    uint64_t t0_ns;
    int t0_set;
    int file_latched;
    int fired;
    uint64_t fire_relseq;
    int max_reported;
} FgcapTriggerState;

typedef struct {
    int should_capture;
    int ev_fired;
    int ev_max_reached;
    int waiting;
    uint64_t relseq;
    uint64_t elapsed_ms;
} FgcapTriggerStep;

static inline FgcapTriggerConfig fgcap_trigger_default_config(void)
{
    FgcapTriggerConfig cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.start_seq = 0;
    cfg.start_ms = 0;
    cfg.max_captures = 8;
    cfg.stride = 1;
    cfg.trigger_file = NULL;
    cfg.file_exists_fn = NULL;
    cfg.file_exists_ctx = NULL;
    return cfg;
}

/* Safe unsigned 64-bit decimal parser: rejects NULL, empty strings, leading '-',
 * '+', whitespace, non-numeric junk, and overflow beyond UINT64_MAX.
 */
static inline uint64_t fgcap_parse_u64(const char *s, uint64_t def_val)
{
    if (!s || !*s) return def_val;
    for (const char *p = s; *p; p++) {
        if (*p < '0' || *p > '9') return def_val;
    }
    errno = 0;
    char *end = NULL;
    unsigned long long v = strtoull(s, &end, 10);
    if (errno == ERANGE || !end || *end != '\0') return def_val;
#if ULLONG_MAX > UINT64_MAX
    if (v > (unsigned long long)UINT64_MAX) return def_val;
#endif
    return (uint64_t)v;
}

static inline uint64_t fgcap_drops_total(const FgcapDrops *d)
{
    if (!d) return 0;
    return d->ringfull + d->bufalloc + d->subfull +
           d->submit_err + d->cb_reset + d->mapfail;
}

static inline int fgcap_default_file_exists(const char *path, void *ctx)
{
    (void)ctx;
    if (!path || !*path) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    fclose(f);
    return 1;
}

static inline void fgcap_trigger_init(FgcapTriggerState *st, const FgcapTriggerConfig *cfg)
{
    if (!st) return;
    memset(st, 0, sizeof(*st));
    if (cfg) {
        st->cfg = *cfg;
    } else {
        st->cfg = fgcap_trigger_default_config();
    }
    if (st->cfg.stride < 1) {
        st->cfg.stride = 1;
    }
    if (st->cfg.trigger_file && st->cfg.trigger_file[0] == '\0') {
        st->cfg.trigger_file = NULL;
    }
}

static inline const char *fgcap_trigger_mode(const FgcapTriggerState *st)
{
    if (!st) return "immediate";
    int has_file = (st->cfg.trigger_file != NULL && st->cfg.trigger_file[0] != '\0');
    int has_seq  = (st->cfg.start_seq > 0);
    int has_time = (st->cfg.start_ms > 0);
    if (has_file) {
        return (has_seq || has_time) ? "file+window" : "file";
    }
    if (has_seq && has_time) return "seq+time";
    if (has_seq) return "seq";
    if (has_time) return "time";
    return "immediate";
}

static inline FgcapTriggerStep fgcap_trigger_step(FgcapTriggerState *st, uint64_t now_ns)
{
    FgcapTriggerStep res;
    memset(&res, 0, sizeof(res));
    if (!st) return res;

    st->relseq++;
    if (!st->t0_set) {
        st->t0_ns = now_ns;
        st->t0_set = 1;
    }
    uint64_t elapsed_ns = (now_ns >= st->t0_ns) ? (now_ns - st->t0_ns) : 0ull;
    uint64_t elapsed_ms = elapsed_ns / 1000000ull;

    res.relseq = st->relseq;
    res.elapsed_ms = elapsed_ms;

    /* Once max_captures is reached, stop capturing and do not poll the filesystem. */
    if (st->captures >= st->cfg.max_captures) {
        if (!st->max_reported) {
            st->max_reported = 1;
            res.ev_max_reached = 1;
        }
        return res;
    }

    int has_file = (st->cfg.trigger_file != NULL && st->cfg.trigger_file[0] != '\0');
    if (has_file && !st->file_latched) {
        FgcapFileExistsFn fn = st->cfg.file_exists_fn ? st->cfg.file_exists_fn : fgcap_default_file_exists;
        if (fn(st->cfg.trigger_file, st->cfg.file_exists_ctx)) {
            st->file_latched = 1;
        }
    }

    if (!st->fired) {
        int file_ok = !has_file || st->file_latched;
        int seq_ok  = (st->relseq >= st->cfg.start_seq);
        int time_ok = (!st->cfg.start_ms || elapsed_ms >= st->cfg.start_ms);
        if (!(file_ok && seq_ok && time_ok)) {
            res.waiting = 1;
            return res;
        }
        st->fired = 1;
        st->fire_relseq = st->relseq;
        res.ev_fired = 1;
    }

    uint64_t stride = (st->cfg.stride < 1) ? 1 : st->cfg.stride;
    if (((st->relseq - st->fire_relseq) % stride) == 0) {
        res.should_capture = 1;
    }
    return res;
}

static inline uint64_t fgcap_trigger_commit_capture(FgcapTriggerState *st)
{
    if (!st) return 0;
    st->captures++;
    return st->captures;
}

#endif /* FGCAP_TRIGGER_H */
