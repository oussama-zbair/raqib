<script setup lang="ts">
const { t, locale, locales } = useI18n();
const config = useRuntimeConfig();
const channelUrl = config.public.channelUrl as string;

// Theme cookie, read on the server so the correct theme is set before paint (no flash).
const theme = useCookie<"dark" | "light">("raqib_theme", { default: () => "dark" });

// Set <html lang>, dir (RTL for Arabic), and data-theme.
const currentDir = computed(() => {
  const l = (locales.value as any[]).find((x) => x.code === locale.value);
  return l?.dir ?? "ltr";
});
useHead({
  htmlAttrs: {
    lang: computed(() => locale.value),
    dir: currentDir,
    "data-theme": computed(() => theme.value),
  },
});
</script>

<template>
  <div>
    <header class="topbar">
      <NuxtLink to="/" class="brand" style="text-decoration: none; color: inherit">
        <span class="logo"><img src="/logo-mark.svg" alt="Raqib" /></span>
        <span>Raqib <span class="ar">رقيب</span></span>
      </NuxtLink>
      <nav class="nav">
        <NuxtLink to="/">{{ t("nav.home") }}</NuxtLink>
        <NuxtLink to="/competitions">{{ t("nav.competitions") }}</NuxtLink>
        <NuxtLink to="/sources">{{ t("nav.sources") }}</NuxtLink>
      </nav>
      <div class="topbar-actions">
        <LangToggle />
        <ThemeToggle />
        <a
          :href="channelUrl"
          target="_blank"
          rel="noopener"
          class="btn btn-telegram nav-cta"
          :aria-label="t('nav.channel')"
        >
          <BrandIcon name="telegram" :size="18" />
          <span class="label">{{ t("nav.channel") }}</span>
        </a>
      </div>
    </header>

    <main>
      <NuxtPage />
    </main>

    <!-- On every page: links to all Raqib channels and social networks. -->
    <SiteFooter />

    <!-- Phone navigation: a bottom tab bar, within reach of the thumb. -->
    <nav class="tabbar" :aria-label="t('nav.home')">
      <NuxtLink to="/">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z" />
        </svg>
        <span>{{ t("nav.home") }}</span>
      </NuxtLink>
      <NuxtLink to="/competitions">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="3" y="7" width="18" height="13" rx="2" />
          <path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M3 13h18" />
        </svg>
        <span>{{ t("nav.competitions") }}</span>
      </NuxtLink>
      <NuxtLink to="/sources">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M3 12h4l3 8 4-16 3 8h4" />
        </svg>
        <span>{{ t("nav.sources") }}</span>
      </NuxtLink>
      <a :href="channelUrl" target="_blank" rel="noopener" class="tab-tg">
        <BrandIcon name="telegram" :size="22" />
        <span>Telegram</span>
      </a>
    </nav>
  </div>
</template>
