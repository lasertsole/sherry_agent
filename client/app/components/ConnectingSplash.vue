<template>
  <div
    class="splash"
    data-test="connecting-splash"
    role="status"
    aria-live="polite">
    <div class="splash-orb" />
    <p class="splash-text">{{ t('connection.connecting') }}</p>
    <div class="splash-dots"><span /><span /><span /></div>
  </div>
</template>

<script lang="ts" setup>
const { t } = useI18n();
</script>

<style scoped>
.splash {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1.25rem;
  background: var(--canvas);
  background-image: radial-gradient(
    circle at 50% 45%,
    color-mix(in srgb, var(--accent) 14%, transparent),
    transparent 60%
  );
}
.splash-orb {
  position: relative;
  width: 4rem;
  height: 4rem;
  border-radius: 50%;
  background: radial-gradient(circle at 35% 35%, var(--accent), color-mix(in srgb, var(--accent) 55%, transparent));
  animation:
    orb-in 0.7s cubic-bezier(0.34, 1.56, 0.64, 1) both,
    orb-breathe 3s ease-in-out 0.7s infinite alternate;
}
.splash-orb::before,
.splash-orb::after {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: 50%;
  border: 2px solid var(--accent);
  opacity: 0;
  animation: ripple 2s ease-out infinite;
}
.splash-orb::after {
  animation-delay: 1s;
}
.splash-text {
  font-size: 0.875rem;
  color: var(--muted);
  margin: 0;
  animation: text-in 0.5s ease 0.3s both;
}
.splash-dots {
  display: flex;
  gap: 0.4rem;
}
.splash-dots span {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent);
  opacity: 0.4;
  animation: dot-bounce 1.2s ease-in-out infinite;
}
.splash-dots span:nth-child(2) {
  animation-delay: 0.2s;
}
.splash-dots span:nth-child(3) {
  animation-delay: 0.4s;
}
@keyframes orb-in {
  from {
    opacity: 0;
    transform: scale(0.3) rotate(-15deg);
  }
  to {
    opacity: 1;
    transform: scale(1) rotate(0);
  }
}
@keyframes orb-breathe {
  from {
    transform: scale(1);
  }
  to {
    transform: scale(1.08);
  }
}
@keyframes ripple {
  0% {
    transform: scale(0.8);
    opacity: 0.6;
  }
  100% {
    transform: scale(2.2);
    opacity: 0;
  }
}
@keyframes text-in {
  from {
    opacity: 0;
    transform: translateY(8px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}
@keyframes dot-bounce {
  0%,
  100% {
    transform: translateY(0);
    opacity: 0.4;
  }
  50% {
    transform: translateY(-6px);
    opacity: 1;
  }
}
.splash-fade-leave-active {
  transition:
    opacity 0.4s ease,
    transform 0.4s ease;
}
.splash-fade-leave-to {
  opacity: 0;
  transform: scale(1.04);
}
</style>
