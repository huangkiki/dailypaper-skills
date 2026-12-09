/* Zero-dependency C11 L1-cache-compact Aho-Corasick + AVX2 HTML token counter. */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#ifdef __AVX2__
#include <immintrin.h>
#endif

enum { AC_MAX_ALPHA = 255, AC_MAX_NODES = 65000, AC_MAX_OUTS = 32000 };
static uint8_t WMAP[256], UMAP[256], SMAP[256];
static int INIT_DONE = 0;

static void init_maps(void) {
    if (INIT_DONE) return;
    memset(WMAP, 0, 256); memset(UMAP, 0, 256); memset(SMAP, 0, 256);
    for (int c = 'a'; c <= 'z'; c++) WMAP[c] = 1;
    for (int c = 'A'; c <= 'Z'; c++) { WMAP[c] = 1; UMAP[c] = 1; SMAP[c] = 2; }
    for (int c = '0'; c <= '9'; c++) WMAP[c] = 1;
    WMAP['_'] = 1; SMAP['<'] = 1; INIT_DONE = 1;
}

typedef struct { int16_t pat_id, next; } ACOut;
typedef struct {
    uint8_t cmap[256], *pat_kind, *pat_wb;
    uint16_t *trans; int16_t *out_head;
    ACOut *outs;
    int32_t alpha, n_nodes, cap_nodes, n_outs, cap_outs, *pat_len, n_pats, failed;
} AC;

static int32_t ac_node(AC *ac) {
    if (ac->failed || ac->n_nodes >= AC_MAX_NODES) { ac->failed = 1; return 0; }
    if (ac->n_nodes >= ac->cap_nodes) {
        ac->cap_nodes = ac->cap_nodes ? ac->cap_nodes * 2 : 256;
        ac->trans = realloc(ac->trans, (size_t)ac->cap_nodes * (size_t)ac->alpha * sizeof(uint16_t));
        ac->out_head = realloc(ac->out_head, (size_t)ac->cap_nodes * sizeof(int16_t));
    }
    int32_t id = ac->n_nodes++;
    memset(ac->trans + (size_t)id * (size_t)ac->alpha, 0, (size_t)ac->alpha * sizeof(uint16_t));
    ac->out_head[id] = -1;
    return id;
}

static void ac_out(AC *ac, int32_t u, int32_t pid) {
    if (ac->failed || ac->n_outs >= AC_MAX_OUTS) { ac->failed = 1; return; }
    if (ac->n_outs >= ac->cap_outs) {
        ac->cap_outs = ac->cap_outs ? ac->cap_outs * 2 : 256;
        ac->outs = realloc(ac->outs, (size_t)ac->cap_outs * sizeof(ACOut));
    }
    int32_t oi = ac->n_outs++;
    ac->outs[oi].pat_id = (int16_t)pid; ac->outs[oi].next = ac->out_head[u]; ac->out_head[u] = (int16_t)oi;
}

void ac_free(void *ptr) {
    AC *ac = (AC *)ptr;
    if (!ac) return;
    free(ac->trans); free(ac->out_head); free(ac->outs); free(ac->pat_len); free(ac->pat_kind); free(ac->pat_wb); free(ac);
}

void *ac_create(const char **pats, const uint8_t *kinds, const uint8_t *wbs, int32_t n) {
    init_maps();
    if (n <= 0 || n > AC_MAX_OUTS) return NULL;
    AC *ac = calloc(1, sizeof(AC));
    ac->n_pats = n; ac->alpha = 1;
    for (int32_t i = 0; i < n; i++) {
        for (const unsigned char *s = (const unsigned char *)pats[i]; *s; s++) {
            unsigned char lo = (*s >= 'A' && *s <= 'Z') ? (unsigned char)(*s + 32) : *s;
            if (!ac->cmap[lo]) {
                if (ac->alpha >= AC_MAX_ALPHA) { ac_free(ac); return NULL; }
                uint8_t id = (uint8_t)(ac->alpha++);
                ac->cmap[lo] = id;
                if (lo >= 'a' && lo <= 'z') ac->cmap[lo - 32] = id;
            }
        }
    }
    ac->pat_len = malloc((size_t)n * sizeof(int32_t));
    ac->pat_kind = malloc((size_t)n); ac->pat_wb = malloc((size_t)n);
    ac_node(ac);
    int32_t A = ac->alpha;
    for (int32_t i = 0; i < n && !ac->failed; i++) {
        const unsigned char *s = (const unsigned char *)pats[i];
        int32_t len = (int32_t)strlen(pats[i]), cur = 0;
        ac->pat_len[i] = len; ac->pat_kind[i] = kinds[i]; ac->pat_wb[i] = wbs[i];
        for (int32_t j = 0; j < len && !ac->failed; j++) {
            uint8_t c = ac->cmap[s[j]];
            uint16_t nxt = ac->trans[cur * A + c];
            if (!nxt) { int32_t id = ac_node(ac); ac->trans[cur * A + c] = (uint16_t)id; nxt = (uint16_t)id; }
            cur = nxt;
        }
        if (cur > 0) ac_out(ac, cur, i);
    }
    if (ac->failed) { ac_free(ac); return NULL; }
    int32_t *q = malloc((size_t)ac->n_nodes * sizeof(int32_t)), qh = 0, qt = 0;
    uint16_t *fail = calloc((size_t)ac->n_nodes, sizeof(uint16_t));
    for (int c = 0; c < A; c++) if (ac->trans[c]) q[qt++] = ac->trans[c];
    while (qh < qt && !ac->failed) {
        int32_t u = q[qh++], f = fail[u];
        for (int32_t oi = ac->out_head[f]; oi != -1; oi = ac->outs[oi].next) ac_out(ac, u, ac->outs[oi].pat_id);
        for (int c = 0; c < A; c++) {
            uint16_t v = ac->trans[u * A + c];
            if (v) { fail[v] = ac->trans[f * A + c]; q[qt++] = v; }
            else ac->trans[u * A + c] = ac->trans[f * A + c];
        }
    }
    free(q); free(fail);
    if (ac->failed) { ac_free(ac); return NULL; }
    return ac;
}

static inline int wb_ok(const unsigned char *s, int32_t len, int32_t start, int32_t end) {
    return !((start > 0 && WMAP[s[start - 1]]) || (end + 1 < len && WMAP[s[end + 1]]));
}

int32_t ac_has_any(void *ptr, const char *text, int32_t len) {
    AC *ac = (AC *)ptr; uint16_t *tr = ac->trans; int16_t *oh = ac->out_head;
    const uint8_t *cm = ac->cmap; int32_t A = ac->alpha; const unsigned char *s = (const unsigned char *)text;
    for (uint32_t st = 0, i = 0; (int32_t)i < len; i++) {
        st = tr[st * (uint32_t)A + cm[s[i]]];
        for (int16_t oi = oh[st]; oi != -1; oi = ac->outs[oi].next) {
            int32_t pid = ac->outs[oi].pat_id;
            if (!ac->pat_wb[pid] || wb_ok(s, len, (int32_t)i - ac->pat_len[pid] + 1, (int32_t)i)) return 1;
        }
    }
    return 0;
}

int32_t ac_has_half_substr(void *ptr, const char *text, int32_t len) {
    AC *ac = (AC *)ptr; uint16_t *tr = ac->trans; int16_t *oh = ac->out_head;
    const uint8_t *cm = ac->cmap; int32_t A = ac->alpha; const unsigned char *s = (const unsigned char *)text;
    for (uint32_t st = 0, i = 0; (int32_t)i < len; i++) {
        st = tr[st * (uint32_t)A + cm[s[i]]];
        for (int16_t oi = oh[st]; oi != -1; oi = ac->outs[oi].next)
            if (ac->pat_len[ac->outs[oi].pat_id] * 2 >= len) return 1;
    }
    return 0;
}

int32_t ac_find_matching_lines(void *ptr, const char *text, int32_t len, int32_t max_lines, int32_t *out_spans, int32_t max_out) {
    AC *ac = (AC *)ptr; uint16_t *tr = ac->trans; int16_t *oh = ac->out_head;
    const uint8_t *cm = ac->cmap; int32_t A = ac->alpha; const unsigned char *s = (const unsigned char *)text;
    uint32_t st = 0; int32_t line = 0, ls = 0, n_out = 0;
    for (int32_t i = 0; i < len && line < max_lines; i++) {
        if (s[i] == '\n') { line++; ls = i + 1; st = 0; continue; }
        st = tr[st * (uint32_t)A + cm[s[i]]];
        for (int16_t oi = oh[st]; oi != -1; oi = ac->outs[oi].next) {
            int32_t pid = ac->outs[oi].pat_id, start = i - ac->pat_len[pid] + 1;
            if (start >= ls && (!ac->pat_wb[pid] || wb_ok(s, len, start, i))) {
                const unsigned char *nl = memchr(s + i + 1, '\n', (size_t)(len - i - 1));
                int32_t le = nl ? (int32_t)(nl - s) : len;
                if (n_out < max_out) { out_spans[n_out * 2] = ls; out_spans[n_out * 2 + 1] = le; n_out++; }
                if (!nl) return n_out;
                i = le; line++; ls = i + 1; st = 0; break;
            }
        }
    }
    return n_out;
}

int32_t ac_score_paper(void *ptr, const char *title, int32_t tlen, const char *abs_s, int32_t alen, int32_t is_trending, int32_t upvotes) {
    AC *ac = (AC *)ptr; uint16_t *tr = ac->trans; int16_t *oh = ac->out_head;
    const uint8_t *cm = ac->cmap; int32_t A = ac->alpha;
    uint8_t hit_stack[256]; int32_t list_stack[256];
    uint8_t *hits = (ac->n_pats <= 256) ? hit_stack : calloc((size_t)ac->n_pats, 1);
    int32_t *hlist = (ac->n_pats <= 256) ? list_stack : malloc((size_t)ac->n_pats * sizeof(int32_t));
    if (ac->n_pats <= 256) memset(hits, 0, (size_t)ac->n_pats);
    int32_t hcnt = 0; uint32_t st = 0;
    const unsigned char *segs[2] = {(const unsigned char *)title, (const unsigned char *)abs_s};
    int32_t slens[2] = {tlen, alen};
    for (int p = 0; p < 2; p++) {
        if (p == 1) st = tr[st * (uint32_t)A + cm[' ']];
        const unsigned char *s = segs[p]; int32_t slen = slens[p];
        for (int32_t i = 0; i < slen; i++) {
            st = tr[st * (uint32_t)A + cm[s[i]]];
            for (int16_t oi = oh[st]; oi != -1; oi = ac->outs[oi].next) {
                int32_t pid = ac->outs[oi].pat_id;
                if (ac->pat_wb[pid] && !wb_ok(s, slen, i - ac->pat_len[pid] + 1, i)) continue;
                if (ac->pat_kind[pid] == 0) { if (hits != hit_stack) { free(hits); free(hlist); } return -999; }
                if (!hits[pid]) hlist[hcnt++] = pid;
                if (p == 0) hits[pid] = 2; else if (!hits[pid]) hits[pid] = 1;
            }
        }
    }
    int32_t score = 0, kw_hits = 0, dom_hits = 0;
    for (int32_t k = 0; k < hcnt; k++) {
        int32_t pid = hlist[k];
        if (ac->pat_kind[pid] == 1) { score += (hits[pid] == 2) ? 3 : 1; kw_hits++; }
        else if (ac->pat_kind[pid] == 2) dom_hits++;
    }
    if (hits != hit_stack) { free(hits); free(hlist); }
    score += (dom_hits >= 2) ? 2 : dom_hits;
    if (is_trending) {
        if (kw_hits > 0 || dom_hits > 0) score += (upvotes >= 10) ? 3 : (upvotes >= 5 ? 2 : (upvotes >= 2 ? 1 : 0));
        else if (upvotes >= 20) score += 1;
    }
    return score;
}

typedef struct { int32_t off, len, count; uint32_t hash; } TokEntry;
static int cmp_tok(const void *a, const void *b) { return ((const TokEntry *)b)->count - ((const TokEntry *)a)->count; }

static inline int is_method_tok(const unsigned char *s, int32_t n) {
    if (n < 2 || n > 48) return 0;
    int i = 0; while (i < n && UMAP[s[i]]) i++;
    if (i >= 2) {
        if (i == n) return 1;
        if ((s[i] == '-' || s[i] == '_') && i + 1 < n) {
            int j = i + 1; while (j < n && s[j] >= '0' && s[j] <= '9') j++;
            if (j == n) return 1;
        }
    }
    int segs = 0; i = 0;
    while (i < n && segs < 3 && UMAP[s[i]]) {
        i++; int lo = 0; while (i < n && s[i] >= 'a' && s[i] <= 'z') { i++; lo++; }
        if (!lo) break;
        if (++segs >= 2 && i == n) return 1;
        if (i < n && s[i] == '-') i++; else break;
    }
    i = 1; int lo = 0; while (i < n && s[i] >= 'a' && s[i] <= 'z') { i++; lo++; }
    if (!lo || i >= n || !UMAP[s[i]]) return 0;
    while (i < n && UMAP[s[i]]) { i++; while (i < n && s[i] >= 'a' && s[i] <= 'z') i++; }
    if (i == n) return 1;
    if (s[i] == 'V') i++;
    int digs = 0; while (i < n && s[i] >= '0' && s[i] <= '9') { i++; digs++; }
    return digs && (i == n || (i + 1 == n && s[i] >= 'a' && s[i] <= 'z'));
}

int32_t html_top_method_tokens(const char *html, int32_t len, char *out, int32_t out_cap) {
    init_maps();
    enum { CAP = 1024 };
    TokEntry tab[CAP], used[CAP]; int32_t n_used = 0;
    memset(tab, 0, sizeof(tab));
    const unsigned char *s = (const unsigned char *)html;
#ifdef __AVX2__
    const __m256i v_lt = _mm256_set1_epi8('<'), v_a_bias = _mm256_set1_epi8((char)('A' + 128)), v_26_bias = _mm256_set1_epi8((char)(26 - 128));
#endif
    for (int32_t i = 0; i < len; ) {
#ifdef __AVX2__
        while (i + 32 <= len) {
            __m256i v = _mm256_loadu_si256((const __m256i *)(s + i));
            uint32_t mask = (uint32_t)_mm256_movemask_epi8(_mm256_or_si256(_mm256_cmpeq_epi8(v, v_lt), _mm256_cmpgt_epi8(v_26_bias, _mm256_sub_epi8(v, v_a_bias))));
            if (mask) { i += __builtin_ctz(mask); break; }
            i += 32;
        }
#endif
        while (i < len && !SMAP[s[i]]) i++;
        if (i >= len) break;
        if (s[i] == '<') { while (++i < len && s[i] != '>'); if (i < len) i++; continue; }
        int32_t start = i, ups = 1;
        if (start > 0 && WMAP[s[start - 1]]) { while (++i < len && WMAP[s[i]]); continue; }
        uint32_t h = (2166136261u ^ s[start]) * 16777619u;
        for (i++; i < len; i++) {
            unsigned char ch = s[i];
            if (WMAP[ch]) { ups += UMAP[ch]; h = (h ^ ch) * 16777619u; continue; }
            if (ch == '-' && i + 1 < len && (UMAP[s[i + 1]] || (s[i + 1] >= '0' && s[i + 1] <= '9'))) { h = (h ^ ch) * 16777619u; continue; }
            break;
        }
        int32_t tlen = i - start;
        if (ups < 2 || tlen > 48) continue;
        for (uint32_t p = 0; p < CAP; p++) {
            TokEntry *e = &tab[(h + p) & (CAP - 1)];
            if (!e->count) { e->off = start; e->len = tlen; e->hash = h; e->count = 1; break; }
            if (e->hash == h && e->len == tlen && s[e->off] == s[start] && memcmp(s + e->off, s + start, (size_t)tlen) == 0) { e->count++; break; }
        }
    }
    for (int32_t k = 0; k < CAP; k++)
        if (tab[k].count >= 2 && is_method_tok(s + tab[k].off, tab[k].len)) used[n_used++] = tab[k];
    qsort(used, (size_t)n_used, sizeof(TokEntry), cmp_tok);
    int32_t pos = 0, lim = n_used < 60 ? n_used : 60;
    for (int32_t k = 0; k < lim && pos + used[k].len + 1 <= out_cap; k++) {
        memcpy(out + pos, html + used[k].off, (size_t)used[k].len); pos += used[k].len; out[pos++] = '\n';
    }
    return pos;
}
