<script setup lang="ts">
const { t, locale } = useI18n();
const config = useRuntimeConfig();
const route = useRoute();
const router = useRouter();
const { data, pending, error } = useRaqibData();
const { date, ago } = useFormat();

const KIND_ICON: Record<string, string> = {
  LISTE: "📋", BAC: "🎒", CPGE: "📐", MASTER: "🎓", DOCTORAT: "🔬", ETUDES: "📚",
};
const ORDER = ["LISTE", "BAC", "CPGE", "MASTER", "DOCTORAT", "ETUDES"];

const kind = ref(String(route.query.type ?? ""));
const q = ref(String(route.query.q ?? ""));
watch([kind, q], () => {
  const query: Record<string, string> = {};
  if (kind.value) query.type = kind.value;
  if (q.value) query.q = q.value;
  router.replace({ query });
});

function norm(s: string | null | undefined): string {
  return (s ?? "").toLowerCase().normalize("NFKD")
    .replace(/[\u0300-\u036f\u064b-\u065f\u0670\u0640]/g, "").replace(/[أإآ]/g, "ا");
}
const all = computed(() => data.value?.students ?? []);
const kinds = computed(() => {
  const counts = new Map<string, number>();
  for (const s of all.value) counts.set(s.kind, (counts.get(s.kind) ?? 0) + 1);
  return ORDER.filter((k) => counts.has(k)).map((k) => [k, counts.get(k)!] as const);
});
const shown = computed(() => {
  const words = norm(q.value).split(/\s+/).filter(Boolean);
  return all.value
    .filter((s) => !kind.value || s.kind === kind.value)
    .filter((s) => words.every((w) => norm(`${s.title} ${s.summary}`).includes(w)));
});
function isNew(iso: string | null): boolean {
  return !!iso && Date.now() - new Date(iso).getTime() < 48 * 3600 * 1000;
}
const dir = computed(() => (locale.value === "ar" ? "rtl" : "ltr"));
</script>

<template>
  <div class="container cx-page">
    <div class="cx-hero">
      <div>
        <h1 class="page-title">🎓 {{ t("students.title") }}</h1>
        <p class="page-sub">{{ t("students.subtitle") }}</p>
      </div>
      <a :href="config.public.channelUrl as string" target="_blank" rel="noopener" class="btn btn-telegram cx-follow">
        <BrandIcon name="telegram" /> {{ t("students.follow") }}
      </a>
    </div>

    <div class="cx-search">
      <span class="cx-search-icon" aria-hidden="true">🔎</span>
      <input v-model="q" type="search" :placeholder="t('students.search')" :aria-label="t('students.search')" />
      <button v-if="q" class="cx-clear" :aria-label="t('competitions.reset')" @click="q = ''">✕</button>
    </div>

    <div v-if="data" class="cx-panel">
      <div class="cx-row">
        <span class="cx-label">🏷 {{ t("students.type") }}</span>
        <div class="cx-chips">
          <button class="chip" :class="{ on: !kind }" @click="kind = ''">
            {{ t("competitions.all") }} <span class="chip-n">{{ all.length }}</span>
          </button>
          <button v-for="[k, n] in kinds" :key="k" class="chip" :class="{ on: kind === k }"
                  @click="kind = kind === k ? '' : k">
            {{ KIND_ICON[k] }} {{ t(`students.kinds.${k}`) }} <span class="chip-n">{{ n }}</span>
          </button>
        </div>
      </div>
    </div>

    <div v-if="pending && !data" class="cx-grid">
      <div v-for="i in 4" :key="i" class="cx-card cx-skeleton"></div>
    </div>
    <div v-else-if="error" class="empty">{{ t("competitions.error") }}</div>

    <template v-else-if="data">
      <div class="cx-meta">
        <span>{{ t("competitions.count", shown.length) }}</span>
        <span>· {{ t("competitions.updatedAt", { when: ago(data.updated_at) }) }}</span>
      </div>

      <div class="cx-grid">
        <article v-for="s in shown" :key="s.url" class="cx-card st-card" :class="`k-${s.kind.toLowerCase()}`">
          <div class="st-top">
            <span class="st-kind">{{ KIND_ICON[s.kind] }} {{ t(`students.kinds.${s.kind}`) }}</span>
            <span v-if="isNew(s.published)" class="cx-new">{{ t("competitions.new") }}</span>
          </div>
          <h3 class="st-title" dir="auto">{{ s.title }}</h3>
          <p v-if="s.summary" class="st-summary" dir="auto">{{ s.summary }}</p>
          <footer class="cx-foot">
            <span class="st-meta">
              <span v-if="s.published">📅 {{ date(s.published) }}</span>
              <span>📰 {{ s.source }}</span>
            </span>
            <a :href="s.url" target="_blank" rel="noopener" class="btn btn-primary cx-btn">
              {{ t("students.read") }} ↗
            </a>
          </footer>
        </article>
      </div>

      <div v-if="!shown.length" class="empty cx-empty">
        <p>{{ all.length ? t("competitions.empty") : t("students.empty") }}</p>
      </div>
      <p class="st-note" :dir="dir">{{ t("students.note") }}</p>
    </template>
  </div>
</template>
