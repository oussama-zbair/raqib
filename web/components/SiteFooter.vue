<script setup lang="ts">
const { t } = useI18n();
const config = useRuntimeConfig();
const year = new Date().getFullYear();
const socials = [
  { name: "telegram", label: "Telegram", url: config.public.channelUrl },
  { name: "whatsapp", label: "WhatsApp", url: config.public.whatsappUrl },
  { name: "facebook", label: "Facebook", url: config.public.facebookUrl },
  { name: "instagram", label: "Instagram", url: config.public.instagramUrl },
] as const;
</script>

<template>
  <footer class="site-footer">
    <div class="footer-inner">
      <div>
        <div class="brand" style="margin-bottom: 12px">
          <span class="logo"><img src="/logo-mark.svg" alt="Raqib" /></span>
          <span>Raqib <span class="ar">رقيب</span></span>
        </div>
        <p style="color: var(--muted); margin: 0; max-width: 320px; line-height: 1.6">
          {{ t("footer.tagline") }}
        </p>
        <div class="socials" :aria-label="t('footer.follow')">
          <a v-for="s in socials" :key="s.name" :href="s.url" target="_blank" rel="noopener"
             class="social" :class="`social-${s.name}`" :aria-label="s.label">
            <BrandIcon :name="s.name" :size="18" />
          </a>
        </div>
        <p class="footer-privacy">🔒 {{ t("footer.privacyNote") }}</p>
      </div>

      <div>
        <h5>{{ t("footer.product") }}</h5>
        <NuxtLink to="/competitions">{{ t("nav.competitions") }}</NuxtLink>
        <NuxtLink to="/etudiants">{{ t("nav.students") }}</NuxtLink>
        <NuxtLink to="/sources">{{ t("footer.status") }}</NuxtLink>
      </div>

      <div>
        <h5>{{ t("footer.community") }}</h5>
        <a :href="config.public.channelUrl as string" target="_blank" rel="noopener"><BrandIcon name="telegram" :size="16" /> {{ t("footer.channel") }}</a>
        <a :href="config.public.whatsappUrl as string" target="_blank" rel="noopener"><BrandIcon name="whatsapp" :size="16" /> {{ t("footer.whatsapp") }}</a>
        <a :href="config.public.discussionUrl as string" target="_blank" rel="noopener">💬 {{ t("footer.discussion") }}</a>
        <a :href="config.public.facebookUrl as string" target="_blank" rel="noopener"><BrandIcon name="facebook" :size="16" /> Facebook</a>
        <a :href="config.public.instagramUrl as string" target="_blank" rel="noopener"><BrandIcon name="instagram" :size="16" /> Instagram</a>
        <a :href="config.public.telegramBotUrl as string" target="_blank" rel="noopener">🤖 {{ t("nav.openBot") }}</a>
      </div>
    </div>
    <div class="footer-bottom">
      © {{ year }} Raqib · رقيب · {{ t("footer.rights") }} ·
      🛠 {{ t("footer.madeBy") }}
      <a :href="config.public.ownerUrl as string" target="_blank" rel="noopener">Oussama Zbair</a>
    </div>
  </footer>
</template>
