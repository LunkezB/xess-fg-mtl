/* fgcap_layer.c - VK_LAYER_XESS_FGCAP
 * Experiment 1E: capture the source image of vkd3d-proton's swapchain blit
 * (the D3D12 user backbuffer) to a host-visible ring buffer.
 *
 * vkd3d-proton's swapchain images lack VK_IMAGE_USAGE_TRANSFER_SRC_BIT, so they
 * cannot be copied. vkd3d-proton blits the D3D12 user backbuffer (source,
 * TRANSFER_SRC) into the swapchain image (destination, TRANSFER_DST). We hook
 * vkCmdBlitImage, call the original FIRST, then record vkCmdCopyImageToBuffer
 * from the source (still in the blit's TRANSFER_SRC_OPTIMAL layout) into a ring
 * buffer. On submit we append an empty submission with a fence; a reader thread
 * maps the buffer only after the fence signals. Present is never blocked.
 * Output: raw bytes, PPM, JSON metadata. If no blit is seen: no capture.
 */
#define _GNU_SOURCE
#include <vulkan/vulkan.h>
#include <vulkan/vk_layer.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "fgcap_trigger.h"

#define MAX_IMGS 4096
#define MAX_SCS 64
#define NRING 8
#define NSUBF 32
#define MAXSUB 16
#define MAXBUF (128ull * 1024ull * 1024ull)

static int g_enabled;
static char g_dir[768];
static char g_logp[800];
static char g_trig_file[768];
static FILE *g_log;
static pthread_mutex_t g_log_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static VkInstance g_inst;
static VkPhysicalDevice g_phys;
static VkDevice g_dev;
static FgcapTriggerState g_trig;
static FgcapDrops g_drops;

static PFN_vkGetInstanceProcAddr g_next_gipa;
static PFN_vkGetDeviceProcAddr g_next_gdpa;
static PFN_vkCreateInstance g_CreateInstance;
static PFN_vkCreateDevice g_CreateDevice;
static PFN_vkDestroyDevice g_DestroyDevice;
static PFN_vkGetPhysicalDeviceMemoryProperties g_GetPhysMem;
static PFN_vkCreateImage g_CreateImage;
static PFN_vkDestroyImage g_DestroyImage;
static PFN_vkCreateSwapchainKHR g_CreateSwapchain;
static PFN_vkDestroySwapchainKHR g_DestroySwapchain;
static PFN_vkGetSwapchainImagesKHR g_GetSwapImages;
static PFN_vkCmdBlitImage g_CmdBlitImage;
static PFN_vkCmdCopyImageToBuffer g_CmdCopyImageToBuffer;
static PFN_vkBeginCommandBuffer g_BeginCommandBuffer;
static PFN_vkQueueSubmit g_QueueSubmit;
static PFN_vkQueueSubmit2 g_QueueSubmit2;
static PFN_vkQueueSubmit2KHR g_QueueSubmit2KHR;
static PFN_vkCreateBuffer g_CreateBuffer;
static PFN_vkDestroyBuffer g_DestroyBuffer;
static PFN_vkGetBufferMemoryRequirements g_GetBufMem;
static PFN_vkBindBufferMemory g_BindBufMem;
static PFN_vkCreateFence g_CreateFence;
static PFN_vkDestroyFence g_DestroyFence;
static PFN_vkGetFenceStatus g_GetFenceStatus;
static PFN_vkResetFences g_ResetFences;
static PFN_vkAllocateMemory g_AllocateMemory;
static PFN_vkFreeMemory g_FreeMemory;
static PFN_vkMapMemory g_MapMemory;
static PFN_vkUnmapMemory g_UnmapMemory;

typedef struct {
    VkImage img;
    VkFormat fmt;
    VkExtent3D ext;
    VkImageUsageFlags usage;
    int swapchain;
    uint32_t sc_index;
    VkSwapchainKHR sc;
} ImgT;
static ImgT g_imgs[MAX_IMGS];

typedef struct {
    VkSwapchainKHR sc;
    VkFormat fmt;
    VkExtent2D ext;
} ScT;
static ScT g_scs[MAX_SCS];

typedef struct {
    VkBuffer buf;
    VkDeviceMemory mem;
    VkDeviceSize cap;
    VkCommandBuffer pend_cb;
    int busy;
    uint32_t sc_index;
    VkFormat fmt;
    uint32_t w, h;
    uint64_t seq, ts_ns;
    uint64_t relseq;
    uint64_t elapsed_ms;
    const char *trigger_mode;
    uint64_t stride;
    FgcapDrops drops_snap;
} Ring;
static Ring g_ring[NRING];

typedef struct {
    VkFence f;
    int in_use;
    int n;
    int slots[MAXSUB];
} SubF;
static SubF g_subf[NSUBF];

static pthread_t g_reader;
static int g_reader_started;
static int g_quit;
static unsigned long g_blits, g_relevant;

static uint64_t now_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec;
}

static void logf_(const char *fmt, ...)
{
    pthread_mutex_lock(&g_log_mu);
    if (g_log) {
        va_list ap;
        va_start(ap, fmt);
        fprintf(g_log, "%llu ", (unsigned long long)now_ns());
        vfprintf(g_log, fmt, ap);
        fputc('\n', g_log);
        fflush(g_log);
        va_end(ap);
    }
    pthread_mutex_unlock(&g_log_mu);
}

static int posix_file_exists(const char *path, void *ctx)
{
    (void)ctx;
    if (!path || !*path) return 0;
    return access(path, F_OK) == 0 ? 1 : 0;
}

static uint32_t fmt_bpp(VkFormat f)
{
    switch (f) {
    case VK_FORMAT_B8G8R8A8_UNORM: case VK_FORMAT_B8G8R8A8_SRGB:
    case VK_FORMAT_R8G8B8A8_UNORM: case VK_FORMAT_R8G8B8A8_SRGB:
    case VK_FORMAT_A2B10G10R10_UNORM_PACK32: case VK_FORMAT_A2R10G10B10_UNORM_PACK32: return 4;
    case VK_FORMAT_R16G16B16A16_SFLOAT: case VK_FORMAT_R16G16B16A16_UNORM:
    case VK_FORMAT_R16G16B16A16_SNORM: case VK_FORMAT_R16G16B16A16_UINT: return 8;
    default: return 4;
    }
}

static float half_to_float(uint16_t h)
{
    uint32_t sign = (uint32_t)(h >> 15) & 1u;
    uint32_t exp  = (uint32_t)(h >> 10) & 0x1Fu;
    uint32_t mant = (uint32_t)h & 0x3FFu;
    uint32_t bits;

    if (exp == 0u) {
        if (mant == 0u) {
            bits = sign << 31;
        } else {
            uint32_t e = 113u; /* 127 - 14 */
            while ((mant & 0x400u) == 0u) {
                mant <<= 1;
                e--;
            }
            mant &= 0x3FFu;
            bits = (sign << 31) | (e << 23) | (mant << 13);
        }
    } else if (exp == 31u) {
        bits = (sign << 31) | 0x7F800000u | (mant << 13);
    } else {
        uint32_t e = exp + 112u; /* exp + (127 - 15) */
        bits = (sign << 31) | (e << 23) | (mant << 13);
    }

    float f;
    memcpy(&f, &bits, sizeof(f));
    return f;
}

static inline unsigned char clamp_f32_to_u8(float t)
{
    float c = !(t > 0.0f) ? 0.0f : (t > 1.0f ? 1.0f : t);
    return (unsigned char)(c * 255.0f + 0.5f);
}

static ImgT *find_img(VkImage i)
{
    for (int k = 0; k < MAX_IMGS; k++)
        if (g_imgs[k].img == i && i) return &g_imgs[k];
    return NULL;
}

static ImgT *slot_img(void)
{
    for (int k = 0; k < MAX_IMGS; k++)
        if (!g_imgs[k].img) return &g_imgs[k];
    return NULL;
}

static ScT *find_sc(VkSwapchainKHR s)
{
    for (int k = 0; k < MAX_SCS; k++)
        if (g_scs[k].sc == s && s) return &g_scs[k];
    return NULL;
}

static ScT *slot_sc(void)
{
    for (int k = 0; k < MAX_SCS; k++)
        if (!g_scs[k].sc) return &g_scs[k];
    return NULL;
}

static uint32_t host_mem_type(uint32_t bits)
{
    VkPhysicalDeviceMemoryProperties mp;
    if (!g_GetPhysMem || !g_phys) return UINT32_MAX;
    g_GetPhysMem(g_phys, &mp);
    const VkMemoryPropertyFlags want =
        VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
    for (uint32_t i = 0; i < mp.memoryTypeCount; i++) {
        if ((bits & (1u << i)) && ((mp.memoryTypes[i].propertyFlags & want) == want))
            return i;
    }
    return UINT32_MAX;
}

static int ensure_buf(Ring *r, VkDeviceSize need)
{
    if (r->buf && r->mem && r->cap >= need) return 1;
    if (r->buf) { g_DestroyBuffer(g_dev, r->buf, NULL); r->buf = VK_NULL_HANDLE; }
    if (r->mem) { g_FreeMemory(g_dev, r->mem, NULL); r->mem = VK_NULL_HANDLE; }
    r->cap = 0;

    if (!need || need > MAXBUF) {
        logf_("BUFSZ bad %llu", (unsigned long long)need);
        return 0;
    }

    VkBufferCreateInfo bi = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = need,
        .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE
    };
    if (g_CreateBuffer(g_dev, &bi, NULL, &r->buf) != VK_SUCCESS) {
        r->buf = VK_NULL_HANDLE;
        return 0;
    }

    VkMemoryRequirements mr;
    g_GetBufMem(g_dev, r->buf, &mr);
    uint32_t mti = host_mem_type(mr.memoryTypeBits);
    if (mti == UINT32_MAX) {
        g_DestroyBuffer(g_dev, r->buf, NULL);
        r->buf = VK_NULL_HANDLE;
        return 0;
    }

    VkMemoryAllocateInfo ai = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = mr.size,
        .memoryTypeIndex = mti
    };
    if (g_AllocateMemory(g_dev, &ai, NULL, &r->mem) != VK_SUCCESS) {
        g_DestroyBuffer(g_dev, r->buf, NULL);
        r->buf = VK_NULL_HANDLE;
        r->mem = VK_NULL_HANDLE;
        return 0;
    }

    if (g_BindBufMem(g_dev, r->buf, r->mem, 0) != VK_SUCCESS) {
        g_DestroyBuffer(g_dev, r->buf, NULL);
        g_FreeMemory(g_dev, r->mem, NULL);
        r->buf = VK_NULL_HANDLE;
        r->mem = VK_NULL_HANDLE;
        return 0;
    }

    r->cap = need;
    logf_("RINGBUF %p size=%llu", (void *)r->buf, (unsigned long long)need);
    return 1;
}

static void save_slot(VkDevice dev, Ring *r)
{
    uint32_t bpp = fmt_bpp(r->fmt);
    VkDeviceSize need = (VkDeviceSize)r->w * (VkDeviceSize)r->h * (VkDeviceSize)bpp;
    void *p = NULL;
    if (g_MapMemory(dev, r->mem, 0, VK_WHOLE_SIZE, 0, &p) != VK_SUCCESS) {
        uint64_t fail_seq = r->seq;
        pthread_mutex_lock(&g_mu);
        g_drops.mapfail++;
        r->busy = 0;
        pthread_mutex_unlock(&g_mu);
        logf_("MAPFAIL seq=%llu", (unsigned long long)fail_seq);
        return;
    }

    char base[1024], raw[1100], ppm[1100], meta[1100];
    snprintf(base, sizeof(base), "%s/fg_%06llu_%ux%u_fmt%d_sc%u",
             g_dir, (unsigned long long)r->seq, r->w, r->h, (int)r->fmt, r->sc_index);
    snprintf(raw, sizeof(raw), "%s.raw", base);
    snprintf(ppm, sizeof(ppm), "%s.ppm", base);
    snprintf(meta, sizeof(meta), "%s.json", base);

    FILE *f = fopen(raw, "wb");
    int ok = 0;
    if (f) {
        ok = (fwrite(p, 1, (size_t)need, f) == (size_t)need);
        fclose(f);
    }

    int ppm_ok = 0;
    FILE *g = fopen(ppm, "wb");
    if (g) {
        fprintf(g, "P6\n%u %u\n255\n", r->w, r->h);
        size_t row_bytes = (size_t)r->w * 3u;
        unsigned char *row = NULL;
        if (r->w > 0 && row_bytes / 3u == (size_t)r->w) {
            row = (unsigned char *)malloc(row_bytes);
        }
        if (row) {
            const unsigned char *q = (const unsigned char *)p;
            int write_ok = 1;
            for (uint32_t y = 0; y < r->h; y++) {
                unsigned char *dst = row;
                for (uint32_t x = 0; x < r->w; x++) {
                    if (r->fmt == VK_FORMAT_B8G8R8A8_UNORM || r->fmt == VK_FORMAT_B8G8R8A8_SRGB) {
                        dst[0] = q[2]; dst[1] = q[1]; dst[2] = q[0];
                    } else if (r->fmt == VK_FORMAT_R8G8B8A8_UNORM || r->fmt == VK_FORMAT_R8G8B8A8_SRGB) {
                        dst[0] = q[0]; dst[1] = q[1]; dst[2] = q[2];
                    } else if (r->fmt == VK_FORMAT_R16G16B16A16_UNORM) {
                        uint16_t ch[3];
                        memcpy(ch, q, sizeof(ch));
                        dst[0] = clamp_f32_to_u8((float)ch[0] / 65535.0f);
                        dst[1] = clamp_f32_to_u8((float)ch[1] / 65535.0f);
                        dst[2] = clamp_f32_to_u8((float)ch[2] / 65535.0f);
                    } else if (r->fmt == VK_FORMAT_R16G16B16A16_SFLOAT) {
                        uint16_t ch[3];
                        memcpy(ch, q, sizeof(ch));
                        dst[0] = clamp_f32_to_u8(half_to_float(ch[0]));
                        dst[1] = clamp_f32_to_u8(half_to_float(ch[1]));
                        dst[2] = clamp_f32_to_u8(half_to_float(ch[2]));
                    } else if (r->fmt == VK_FORMAT_A2B10G10R10_UNORM_PACK32) {
                        uint32_t px;
                        memcpy(&px, q, sizeof(px));
                        dst[0] = (unsigned char)(((px & 0x3FFu) * 255u + 511u) / 1023u);
                        dst[1] = (unsigned char)((((px >> 10) & 0x3FFu) * 255u + 511u) / 1023u);
                        dst[2] = (unsigned char)((((px >> 20) & 0x3FFu) * 255u + 511u) / 1023u);
                    } else if (r->fmt == VK_FORMAT_A2R10G10B10_UNORM_PACK32) {
                        uint32_t px;
                        memcpy(&px, q, sizeof(px));
                        dst[0] = (unsigned char)((((px >> 20) & 0x3FFu) * 255u + 511u) / 1023u);
                        dst[1] = (unsigned char)((((px >> 10) & 0x3FFu) * 255u + 511u) / 1023u);
                        dst[2] = (unsigned char)(((px & 0x3FFu) * 255u + 511u) / 1023u);
                    } else {
                        dst[0] = q[0]; dst[1] = q[1]; dst[2] = q[2];
                    }
                    dst += 3;
                    q += bpp;
                }
                if (fwrite(row, 1, row_bytes, g) != row_bytes) {
                    write_ok = 0;
                    break;
                }
            }
            free(row);
            ppm_ok = write_ok;
        }
        fclose(g);
    }

    FILE *m = fopen(meta, "w");
    if (m) {
        const char *mode = r->trigger_mode ? r->trigger_mode : "immediate";
        uint64_t dtotal = fgcap_drops_total(&r->drops_snap);
        fprintf(m,
                "{\"seq\":%llu,\"ts_ns\":%llu,\"width\":%u,\"height\":%u,\"format\":%d,\"bpp\":%u,"
                "\"bytes\":%llu,\"swapchain_index\":%u,\"relseq\":%llu,\"elapsed_ms\":%llu,"
                "\"trigger_mode\":\"%s\",\"stride\":%llu,"
                "\"drops_ringfull\":%llu,\"drops_bufalloc\":%llu,\"drops_subfull\":%llu,"
                "\"drops_submit_err\":%llu,\"drops_cb_reset\":%llu,\"drops_mapfail\":%llu,"
                "\"drops_total\":%llu}\n",
                (unsigned long long)r->seq,
                (unsigned long long)r->ts_ns,
                r->w, r->h, (int)r->fmt, bpp,
                (unsigned long long)need, r->sc_index,
                (unsigned long long)r->relseq,
                (unsigned long long)r->elapsed_ms,
                mode,
                (unsigned long long)r->stride,
                (unsigned long long)r->drops_snap.ringfull,
                (unsigned long long)r->drops_snap.bufalloc,
                (unsigned long long)r->drops_snap.subfull,
                (unsigned long long)r->drops_snap.submit_err,
                (unsigned long long)r->drops_snap.cb_reset,
                (unsigned long long)r->drops_snap.mapfail,
                (unsigned long long)dtotal);
        fclose(m);
    }

    g_UnmapMemory(dev, r->mem);
    uint64_t saved_seq = r->seq;
    uint32_t saved_w = r->w;
    uint32_t saved_h = r->h;
    VkFormat saved_fmt = r->fmt;

    pthread_mutex_lock(&g_mu);
    r->busy = 0;
    pthread_mutex_unlock(&g_mu);

    logf_("SAVED seq=%llu %ux%u fmt=%d raw=%d ppm=%d",
          (unsigned long long)saved_seq, saved_w, saved_h, (int)saved_fmt, ok, ppm_ok);
}

static void *reader_main(void *a)
{
    (void)a;
    for (;;) {
        pthread_mutex_lock(&g_mu);
        int quit = g_quit;
        VkDevice dev = g_dev;
        pthread_mutex_unlock(&g_mu);
        if (quit) break;
        if (!dev) {
            usleep(2000);
            continue;
        }

        for (int i = 0; i < NSUBF; i++) {
            VkFence f = VK_NULL_HANDLE;
            int n = 0;
            int slots[MAXSUB];

            pthread_mutex_lock(&g_mu);
            if (g_quit || g_dev != dev) {
                pthread_mutex_unlock(&g_mu);
                break;
            }
            SubF *s = &g_subf[i];
            if (s->in_use && s->f) {
                f = s->f;
                n = s->n;
                if (n > MAXSUB) n = MAXSUB;
                for (int k = 0; k < n; k++) slots[k] = s->slots[k];
            }
            pthread_mutex_unlock(&g_mu);

            if (!f) continue;
            if (g_GetFenceStatus(dev, f) == VK_SUCCESS) {
                for (int k = 0; k < n; k++) {
                    save_slot(dev, &g_ring[slots[k]]);
                }
                pthread_mutex_lock(&g_mu);
                if (g_dev == dev && g_subf[i].f == f) {
                    g_ResetFences(dev, 1, &f);
                    g_subf[i].in_use = 0;
                    g_subf[i].n = 0;
                }
                pthread_mutex_unlock(&g_mu);
            }
        }
        usleep(2000);
    }
    return NULL;
}

static VKAPI_ATTR VkResult VKAPI_CALL h_CreateImage(VkDevice d, const VkImageCreateInfo *ci, const VkAllocationCallbacks *a, VkImage *im)
{
    VkResult r = g_CreateImage(d, ci, a, im);
    if (r == VK_SUCCESS && im && *im) {
        pthread_mutex_lock(&g_mu);
        ImgT *t = slot_img();
        if (t) {
            t->img = *im;
            t->fmt = ci->format;
            t->ext = ci->extent;
            t->usage = ci->usage;
            t->swapchain = 0;
            t->sc_index = 0;
            t->sc = VK_NULL_HANDLE;
        }
        pthread_mutex_unlock(&g_mu);
        if (ci->usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT) {
            logf_("CreateImage %p fmt=%d %ux%u usage=0x%x SRC",
                  (void *)*im, (int)ci->format, ci->extent.width, ci->extent.height, ci->usage);
        }
    }
    return r;
}

static VKAPI_ATTR void VKAPI_CALL h_DestroyImage(VkDevice d, VkImage im, const VkAllocationCallbacks *a)
{
    pthread_mutex_lock(&g_mu);
    ImgT *t = find_img(im);
    if (t) memset(t, 0, sizeof(*t));
    pthread_mutex_unlock(&g_mu);
    g_DestroyImage(d, im, a);
}

static VKAPI_ATTR VkResult VKAPI_CALL h_CreateSwapchain(VkDevice d, const VkSwapchainCreateInfoKHR *ci, const VkAllocationCallbacks *a, VkSwapchainKHR *sc)
{
    VkResult r = g_CreateSwapchain(d, ci, a, sc);
    if (r == VK_SUCCESS && sc && *sc) {
        pthread_mutex_lock(&g_mu);
        ScT *t = slot_sc();
        if (t) {
            t->sc = *sc;
            t->fmt = ci->imageFormat;
            t->ext = ci->imageExtent;
        }
        pthread_mutex_unlock(&g_mu);
        logf_("CreateSwapchain %p fmt=%d %ux%u usage=0x%x",
              (void *)*sc, (int)ci->imageFormat, ci->imageExtent.width, ci->imageExtent.height, ci->imageUsage);
    }
    return r;
}

static VKAPI_ATTR void VKAPI_CALL h_DestroySwapchain(VkDevice d, VkSwapchainKHR sc, const VkAllocationCallbacks *a)
{
    pthread_mutex_lock(&g_mu);
    ScT *s = find_sc(sc);
    if (s) memset(s, 0, sizeof(*s));
    for (int i = 0; i < MAX_IMGS; i++)
        if (g_imgs[i].sc == sc) memset(&g_imgs[i], 0, sizeof(g_imgs[i]));
    pthread_mutex_unlock(&g_mu);
    g_DestroySwapchain(d, sc, a);
}

static VKAPI_ATTR VkResult VKAPI_CALL h_GetSwapImages(VkDevice d, VkSwapchainKHR sc, uint32_t *n, VkImage *imgs)
{
    VkResult r = g_GetSwapImages(d, sc, n, imgs);
    if (r == VK_SUCCESS && imgs && n) {
        uint32_t count = *n;
        pthread_mutex_lock(&g_mu);
        ScT *s = find_sc(sc);
        VkFormat sfmt = s ? s->fmt : VK_FORMAT_UNDEFINED;
        VkExtent2D sext = s ? s->ext : (VkExtent2D){0, 0};
        for (uint32_t i = 0; i < count; i++) {
            ImgT *t = find_img(imgs[i]);
            if (!t) t = slot_img();
            if (t) {
                t->img = imgs[i];
                t->fmt = sfmt;
                t->ext = (VkExtent3D){sext.width, sext.height, 1};
                t->swapchain = 1;
                t->sc_index = i;
                t->sc = sc;
            }
        }
        pthread_mutex_unlock(&g_mu);
        logf_("GetSwapchainImages %p count=%u", (void *)sc, count);
    }
    return r;
}

static int free_slot(void)
{
    for (int i = 0; i < NRING; i++)
        if (!g_ring[i].busy) return i;
    return -1;
}

static VKAPI_ATTR void VKAPI_CALL h_CmdBlitImage(
    VkCommandBuffer cb, VkImage src, VkImageLayout sl,
    VkImage dst, VkImageLayout dl, uint32_t n, const VkImageBlit *reg, VkFilter f)
{
    g_CmdBlitImage(cb, src, sl, dst, dl, n, reg, f);   /* original FIRST */
    if (!g_enabled || !n) return;

    pthread_mutex_lock(&g_mu);
    if (!g_dev) {
        pthread_mutex_unlock(&g_mu);
        return;
    }
    g_blits++;
    ImgT *di = find_img(dst), *si = find_img(src);
    int want = di && di->swapchain && si && !si->swapchain &&
               (si->usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT) &&
               si->ext.width && si->ext.height;
    if (!want) {
        pthread_mutex_unlock(&g_mu);
        return;
    }

    g_relevant++;
    uint64_t ts = now_ns();
    FgcapTriggerStep step = fgcap_trigger_step(&g_trig, ts);
    const char *tmode = fgcap_trigger_mode(&g_trig);
    uint64_t tstart = g_trig.cfg.start_seq;
    uint64_t tstart_ms = g_trig.cfg.start_ms;
    uint64_t tstride = g_trig.cfg.stride;
    uint64_t tcaptures = g_trig.captures;

    if (step.ev_max_reached) {
        pthread_mutex_unlock(&g_mu);
        logf_("WINDOW max reached relseq=%llu captures=%llu mode=%s",
              (unsigned long long)step.relseq, (unsigned long long)tcaptures, tmode);
        return;
    }

    if (!step.should_capture) {
        int log_wait = step.waiting && (step.relseq % 100 == 1);
        pthread_mutex_unlock(&g_mu);
        if (log_wait) {
            logf_("WINDOW waiting relseq=%llu start=%llu elapsed_ms=%llu start_ms=%llu mode=%s",
                  (unsigned long long)step.relseq, (unsigned long long)tstart,
                  (unsigned long long)step.elapsed_ms, (unsigned long long)tstart_ms, tmode);
        }
        return;
    }

    /* Copy source/destination metadata to locals before any unlock */
    uint32_t sc_index = di->sc_index;
    VkFormat fmt = si->fmt;
    uint32_t w = si->ext.width;
    uint32_t h = si->ext.height;

    int idx = free_slot();
    if (idx < 0) {
        g_drops.ringfull++;
        pthread_mutex_unlock(&g_mu);
        if (step.ev_fired) {
            logf_("TRIGGER_FIRED relseq=%llu elapsed_ms=%llu mode=%s",
                  (unsigned long long)step.relseq, (unsigned long long)step.elapsed_ms, tmode);
        }
        logf_("RINGFULL blit src=%p", (void *)src);
        return;
    }

    Ring *r = &g_ring[idx];
    uint32_t bpp = fmt_bpp(fmt);
    VkDeviceSize need = (VkDeviceSize)w * (VkDeviceSize)h * (VkDeviceSize)bpp;
    if (!ensure_buf(r, need)) {
        g_drops.bufalloc++;
        pthread_mutex_unlock(&g_mu);
        if (step.ev_fired) {
            logf_("TRIGGER_FIRED relseq=%llu elapsed_ms=%llu mode=%s",
                  (unsigned long long)step.relseq, (unsigned long long)step.elapsed_ms, tmode);
        }
        logf_("BUFALLOC fail need=%llu", (unsigned long long)need);
        return;
    }

    uint64_t seq = fgcap_trigger_commit_capture(&g_trig);
    VkBufferImageCopy bc = {0};
    bc.imageSubresource = (VkImageSubresourceLayers){VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
    bc.imageExtent = (VkExtent3D){w, h, 1};
    g_CmdCopyImageToBuffer(cb, src, sl, r->buf, 1, &bc);

    r->pend_cb = cb;
    r->busy = 1;
    r->sc_index = sc_index;
    r->fmt = fmt;
    r->w = w;
    r->h = h;
    r->seq = seq;
    r->ts_ns = ts;
    r->relseq = step.relseq;
    r->elapsed_ms = step.elapsed_ms;
    r->trigger_mode = tmode;
    r->stride = tstride;
    r->drops_snap = g_drops;

    pthread_mutex_unlock(&g_mu);

    if (step.ev_fired) {
        logf_("TRIGGER_FIRED relseq=%llu elapsed_ms=%llu mode=%s",
              (unsigned long long)step.relseq, (unsigned long long)step.elapsed_ms, tmode);
    }
    logf_("BLIT src=%p dst=%p sc%u %ux%u fmt=%d layout=%d -> ring%d seq=%llu relseq=%llu",
          (void *)src, (void *)dst, sc_index, w, h, (int)fmt, (int)sl, idx,
          (unsigned long long)seq, (unsigned long long)step.relseq);
}

static int cb_in(const VkCommandBuffer *cbs, int nc, VkCommandBuffer cb)
{
    for (int i = 0; i < nc; i++)
        if (cbs[i] == cb) return 1;
    return 0;
}

static void submit_fence(VkQueue q, VkCommandBuffer *cbs, int nc)
{
    pthread_mutex_lock(&g_mu);
    if (!g_dev) {
        pthread_mutex_unlock(&g_mu);
        return;
    }

    int pidx[NRING], np = 0;
    for (int i = 0; i < NRING; i++)
        if (g_ring[i].pend_cb && cb_in(cbs, nc, g_ring[i].pend_cb))
            pidx[np++] = i;
    if (!np) {
        pthread_mutex_unlock(&g_mu);
        return;
    }

    SubF *sf = NULL;
    for (int i = 0; i < NSUBF; i++) {
        if (!g_subf[i].in_use) {
            sf = &g_subf[i];
            break;
        }
    }
    if (!sf) {
        for (int k = 0; k < np; k++) {
            g_ring[pidx[k]].pend_cb = VK_NULL_HANDLE;
            g_ring[pidx[k]].busy = 0;
        }
        g_drops.subfull += (uint64_t)np;
        pthread_mutex_unlock(&g_mu);
        logf_("SUBFULL dropped %d", np);
        return;
    }

    if (!sf->f) {
        VkFenceCreateInfo fi = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
        if (g_CreateFence(g_dev, &fi, NULL, &sf->f) != VK_SUCCESS) {
            sf->f = VK_NULL_HANDLE;
            for (int k = 0; k < np; k++) {
                g_ring[pidx[k]].pend_cb = VK_NULL_HANDLE;
                g_ring[pidx[k]].busy = 0;
            }
            g_drops.submit_err += (uint64_t)np;
            pthread_mutex_unlock(&g_mu);
            logf_("CREATEFENCE fail dropped %d", np);
            return;
        }
    }

    VkResult rr = g_QueueSubmit(q, 0, NULL, sf->f);   /* empty submit AFTER original: fence signals after prior work */
    if (rr != VK_SUCCESS) {
        for (int k = 0; k < np; k++) {
            g_ring[pidx[k]].pend_cb = VK_NULL_HANDLE;
            g_ring[pidx[k]].busy = 0;
        }
        g_drops.submit_err += (uint64_t)np;
        pthread_mutex_unlock(&g_mu);
        logf_("FENCESUBMIT fail %d dropped %d", (int)rr, np);
        return;
    }

    sf->in_use = 1;
    sf->n = 0;
    for (int k = 0; k < np && sf->n < MAXSUB; k++) {
        sf->slots[sf->n++] = pidx[k];
        g_ring[pidx[k]].pend_cb = VK_NULL_HANDLE;
    }
    pthread_mutex_unlock(&g_mu);
    logf_("SUBMIT fence associated %d slot(s)", np);
}

static VKAPI_ATTR VkResult VKAPI_CALL h_QueueSubmit(VkQueue q, uint32_t c, const VkSubmitInfo *si, VkFence f)
{
    VkResult r = g_QueueSubmit(q, c, si, f);
    if (g_enabled && r == VK_SUCCESS && c) {
        VkCommandBuffer cbs[64];
        int nc = 0;
        for (uint32_t i = 0; i < c && nc < 64; i++)
            for (uint32_t j = 0; j < si[i].commandBufferCount && nc < 64; j++)
                cbs[nc++] = si[i].pCommandBuffers[j];
        submit_fence(q, cbs, nc);
    }
    return r;
}

static VKAPI_ATTR VkResult VKAPI_CALL h_QueueSubmit2(VkQueue q, uint32_t c, const VkSubmitInfo2 *si, VkFence f)
{
    VkResult r = g_QueueSubmit2 ? g_QueueSubmit2(q, c, si, f) :
                 (g_QueueSubmit2KHR ? g_QueueSubmit2KHR(q, c, si, f) : VK_ERROR_FEATURE_NOT_PRESENT);
    if (g_enabled && r == VK_SUCCESS && c) {
        VkCommandBuffer cbs[64];
        int nc = 0;
        for (uint32_t i = 0; i < c && nc < 64; i++)
            for (uint32_t j = 0; j < si[i].commandBufferInfoCount && nc < 64; j++)
                cbs[nc++] = si[i].pCommandBufferInfos[j].commandBuffer;
        submit_fence(q, cbs, nc);
    }
    return r;
}

static VKAPI_ATTR VkResult VKAPI_CALL h_BeginCommandBuffer(VkCommandBuffer cb, const VkCommandBufferBeginInfo *bi)
{
    VkResult r = g_BeginCommandBuffer(cb, bi);
    if (r == VK_SUCCESS) {
        pthread_mutex_lock(&g_mu);
        for (int i = 0; i < NRING; i++) {
            if (g_ring[i].pend_cb == cb) {
                g_ring[i].pend_cb = VK_NULL_HANDLE;
                g_ring[i].busy = 0;
                g_drops.cb_reset++;
            }
        }
        pthread_mutex_unlock(&g_mu);
    }
    return r;
}

static VkLayerInstanceCreateInfo *inst_chain(const VkInstanceCreateInfo *ci)
{
    VkLayerInstanceCreateInfo *p = (VkLayerInstanceCreateInfo *)ci->pNext;
    while (p && !(p->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO && p->function == VK_LAYER_LINK_INFO))
        p = (VkLayerInstanceCreateInfo *)p->pNext;
    return p;
}

static VkLayerDeviceCreateInfo *dev_chain(const VkDeviceCreateInfo *ci)
{
    VkLayerDeviceCreateInfo *p = (VkLayerDeviceCreateInfo *)ci->pNext;
    while (p && !(p->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO && p->function == VK_LAYER_LINK_INFO))
        p = (VkLayerDeviceCreateInfo *)p->pNext;
    return p;
}

static VKAPI_ATTR VkResult VKAPI_CALL fgcap_CreateInstance(const VkInstanceCreateInfo *ci, const VkAllocationCallbacks *a, VkInstance *out)
{
    VkLayerInstanceCreateInfo *ch = inst_chain(ci);
    if (!ch) return VK_ERROR_INITIALIZATION_FAILED;
    g_next_gipa = ch->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    ch->u.pLayerInfo = ch->u.pLayerInfo->pNext;
    g_CreateInstance = (PFN_vkCreateInstance)g_next_gipa(NULL, "vkCreateInstance");
    VkResult r = g_CreateInstance(ci, a, out);
    if (r == VK_SUCCESS) {
        g_inst = *out;
        g_GetPhysMem = (PFN_vkGetPhysicalDeviceMemoryProperties)g_next_gipa(g_inst, "vkGetPhysicalDeviceMemoryProperties");
    }
    logf_("CreateInstance r=%d", (int)r);
    return r;
}

static VKAPI_ATTR VkResult VKAPI_CALL fgcap_CreateDevice(VkPhysicalDevice pd, const VkDeviceCreateInfo *ci, const VkAllocationCallbacks *a, VkDevice *out)
{
    VkLayerDeviceCreateInfo *ch = dev_chain(ci);
    if (!ch) return VK_ERROR_INITIALIZATION_FAILED;
    g_next_gipa = ch->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    g_next_gdpa = ch->u.pLayerInfo->pfnNextGetDeviceProcAddr;
    ch->u.pLayerInfo = ch->u.pLayerInfo->pNext;
    g_CreateDevice = (PFN_vkCreateDevice)g_next_gipa(g_inst, "vkCreateDevice");
    VkResult r = g_CreateDevice(pd, ci, a, out);
    if (r != VK_SUCCESS) return r;

    pthread_mutex_lock(&g_mu);
    g_dev = *out;
    g_phys = pd;
    #define D(n,v,t) v = (t)g_next_gdpa(g_dev, n)
    D("vkCreateImage", g_CreateImage, PFN_vkCreateImage);
    D("vkDestroyImage", g_DestroyImage, PFN_vkDestroyImage);
    D("vkCreateSwapchainKHR", g_CreateSwapchain, PFN_vkCreateSwapchainKHR);
    D("vkDestroySwapchainKHR", g_DestroySwapchain, PFN_vkDestroySwapchainKHR);
    D("vkGetSwapchainImagesKHR", g_GetSwapImages, PFN_vkGetSwapchainImagesKHR);
    D("vkCmdBlitImage", g_CmdBlitImage, PFN_vkCmdBlitImage);
    D("vkCmdCopyImageToBuffer", g_CmdCopyImageToBuffer, PFN_vkCmdCopyImageToBuffer);
    D("vkBeginCommandBuffer", g_BeginCommandBuffer, PFN_vkBeginCommandBuffer);
    D("vkQueueSubmit", g_QueueSubmit, PFN_vkQueueSubmit);
    D("vkQueueSubmit2", g_QueueSubmit2, PFN_vkQueueSubmit2);
    D("vkQueueSubmit2KHR", g_QueueSubmit2KHR, PFN_vkQueueSubmit2KHR);
    D("vkCreateBuffer", g_CreateBuffer, PFN_vkCreateBuffer);
    D("vkDestroyBuffer", g_DestroyBuffer, PFN_vkDestroyBuffer);
    D("vkGetBufferMemoryRequirements", g_GetBufMem, PFN_vkGetBufferMemoryRequirements);
    D("vkBindBufferMemory", g_BindBufMem, PFN_vkBindBufferMemory);
    D("vkCreateFence", g_CreateFence, PFN_vkCreateFence);
    D("vkDestroyFence", g_DestroyFence, PFN_vkDestroyFence);
    D("vkGetFenceStatus", g_GetFenceStatus, PFN_vkGetFenceStatus);
    D("vkResetFences", g_ResetFences, PFN_vkResetFences);
    D("vkAllocateMemory", g_AllocateMemory, PFN_vkAllocateMemory);
    D("vkFreeMemory", g_FreeMemory, PFN_vkFreeMemory);
    D("vkMapMemory", g_MapMemory, PFN_vkMapMemory);
    D("vkUnmapMemory", g_UnmapMemory, PFN_vkUnmapMemory);
    D("vkDestroyDevice", g_DestroyDevice, PFN_vkDestroyDevice);
    #undef D
    g_quit = 0;
    g_reader_started = 0;
    if (pthread_create(&g_reader, NULL, reader_main, NULL) == 0) {
        g_reader_started = 1;
    }
    VkDevice dev_copy = g_dev;
    pthread_mutex_unlock(&g_mu);

    logf_("CreateDevice r=0 dev=%p", (void *)dev_copy);
    return r;
}

static VKAPI_ATTR void VKAPI_CALL fgcap_DestroyDevice(VkDevice d, const VkAllocationCallbacks *a)
{
    int is_our_dev = 0;
    int should_join = 0;

    pthread_mutex_lock(&g_mu);
    if (d && d == g_dev) {
        is_our_dev = 1;
        g_quit = 1;
        should_join = g_reader_started;
        g_reader_started = 0;
    }
    pthread_mutex_unlock(&g_mu);

    if (should_join) {
        pthread_join(g_reader, NULL);
    }

    if (is_our_dev) {
        pthread_mutex_lock(&g_mu);
        for (int i = 0; i < NSUBF; i++) {
            if (g_subf[i].f) g_DestroyFence(d, g_subf[i].f, NULL);
        }
        memset(g_subf, 0, sizeof(g_subf));

        for (int i = 0; i < NRING; i++) {
            if (g_ring[i].buf) g_DestroyBuffer(d, g_ring[i].buf, NULL);
            if (g_ring[i].mem) g_FreeMemory(d, g_ring[i].mem, NULL);
        }
        memset(g_ring, 0, sizeof(g_ring));
        memset(g_imgs, 0, sizeof(g_imgs));
        memset(g_scs, 0, sizeof(g_scs));

        unsigned long blits = g_blits;
        unsigned long relevant = g_relevant;
        FgcapDrops dsnap = g_drops;
        g_dev = VK_NULL_HANDLE;
        g_phys = VK_NULL_HANDLE;
        pthread_mutex_unlock(&g_mu);

        logf_("DestroyDevice blits=%lu relevant=%lu drops_total=%llu "
              "(ringfull=%llu bufalloc=%llu subfull=%llu submit_err=%llu cb_reset=%llu mapfail=%llu)",
              blits, relevant,
              (unsigned long long)fgcap_drops_total(&dsnap),
              (unsigned long long)dsnap.ringfull,
              (unsigned long long)dsnap.bufalloc,
              (unsigned long long)dsnap.subfull,
              (unsigned long long)dsnap.submit_err,
              (unsigned long long)dsnap.cb_reset,
              (unsigned long long)dsnap.mapfail);
    }

    if (g_DestroyDevice) g_DestroyDevice(d, a);
}

__attribute__((visibility("default"))) PFN_vkVoidFunction VKAPI_CALL fgcap_GetDeviceProcAddr(VkDevice dev, const char *name)
{
    if (!name) return NULL;
    if (!strcmp(name, "vkGetDeviceProcAddr")) return (PFN_vkVoidFunction)fgcap_GetDeviceProcAddr;
    if (!strcmp(name, "vkCreateImage")) return (PFN_vkVoidFunction)h_CreateImage;
    if (!strcmp(name, "vkDestroyImage")) return (PFN_vkVoidFunction)h_DestroyImage;
    if (!strcmp(name, "vkCreateSwapchainKHR")) return (PFN_vkVoidFunction)h_CreateSwapchain;
    if (!strcmp(name, "vkDestroySwapchainKHR")) return (PFN_vkVoidFunction)h_DestroySwapchain;
    if (!strcmp(name, "vkGetSwapchainImagesKHR")) return (PFN_vkVoidFunction)h_GetSwapImages;
    if (!strcmp(name, "vkCmdBlitImage")) return (PFN_vkVoidFunction)h_CmdBlitImage;
    if (!strcmp(name, "vkBeginCommandBuffer")) return (PFN_vkVoidFunction)h_BeginCommandBuffer;
    if (!strcmp(name, "vkQueueSubmit")) return (PFN_vkVoidFunction)h_QueueSubmit;
    if (!strcmp(name, "vkQueueSubmit2")) return (PFN_vkVoidFunction)h_QueueSubmit2;
    if (!strcmp(name, "vkQueueSubmit2KHR")) return (PFN_vkVoidFunction)h_QueueSubmit2;
    if (!strcmp(name, "vkDestroyDevice")) return (PFN_vkVoidFunction)fgcap_DestroyDevice;
    return g_next_gdpa ? g_next_gdpa(dev, name) : NULL;
}

__attribute__((visibility("default"))) PFN_vkVoidFunction VKAPI_CALL fgcap_GetInstanceProcAddr(VkInstance inst, const char *name)
{
    if (!name) return NULL;
    if (!strcmp(name, "vkGetInstanceProcAddr")) return (PFN_vkVoidFunction)fgcap_GetInstanceProcAddr;
    if (!strcmp(name, "vkGetDeviceProcAddr")) return (PFN_vkVoidFunction)fgcap_GetDeviceProcAddr;
    if (!strcmp(name, "vkCreateInstance")) return (PFN_vkVoidFunction)fgcap_CreateInstance;
    if (!strcmp(name, "vkCreateDevice")) return (PFN_vkVoidFunction)fgcap_CreateDevice;
    return g_next_gipa ? g_next_gipa(inst, name) : NULL;
}

__attribute__((constructor)) static void fgcap_init(void)
{
    const char *e = getenv("XMX_FGCAP");
    g_enabled = (e && atoi(e));

    FgcapTriggerConfig cfg = fgcap_trigger_default_config();
    cfg.max_captures = fgcap_parse_u64(getenv("XMX_FGCAP_MAX"), 8);
    cfg.start_seq = fgcap_parse_u64(getenv("XMX_FGCAP_START"), 0);
    cfg.start_ms = fgcap_parse_u64(getenv("XMX_FGCAP_START_MS"), 0);
    cfg.stride = fgcap_parse_u64(getenv("XMX_FGCAP_STRIDE"), 1);

    const char *tf = getenv("XMX_FGCAP_TRIGGER_FILE");
    if (tf && *tf) {
        snprintf(g_trig_file, sizeof(g_trig_file), "%s", tf);
        cfg.trigger_file = g_trig_file;
    } else {
        g_trig_file[0] = '\0';
        cfg.trigger_file = NULL;
    }
    cfg.file_exists_fn = posix_file_exists;
    cfg.file_exists_ctx = NULL;
    fgcap_trigger_init(&g_trig, &cfg);
    memset(&g_drops, 0, sizeof(g_drops));

    const char *d = getenv("XMX_FGCAP_DIR");
    if (!d || !*d || strlen(d) >= sizeof(g_dir)) { g_enabled = 0; return; }
    snprintf(g_dir, sizeof(g_dir), "%s", d);
    const char *l = getenv("XMX_FGCAP_LOG");
    snprintf(g_logp, sizeof(g_logp), "%s", (l && *l) ? l : "");
    if (!*g_logp) snprintf(g_logp, sizeof(g_logp), "%s/fgcap.log", g_dir);

    if (g_enabled) {
        mkdir(g_dir, 0700);
        g_log = fopen(g_logp, "a");
        logf_("TRIGGER_ARMED mode=%s start=%llu start_ms=%llu max=%llu stride=%llu file=%s",
              fgcap_trigger_mode(&g_trig),
              (unsigned long long)g_trig.cfg.start_seq,
              (unsigned long long)g_trig.cfg.start_ms,
              (unsigned long long)g_trig.cfg.max_captures,
              (unsigned long long)g_trig.cfg.stride,
              g_trig.cfg.trigger_file ? g_trig.cfg.trigger_file : "none");
    }
}
