import { defineAsyncComponent, defineComponent, h, type Component } from 'vue';
import { useI18n } from 'vue-i18n';

/** A fresh wrapper on retry avoids Vue retaining a rejected import promise. */
export function loadPanel(loader: () => Promise<{ default: Component }>, retry: () => void) {
  return defineAsyncComponent({
    loader: async () => (await loader()).default,
    delay: 140,
    suspensible: false,
    loadingComponent: defineComponent({
      inheritAttrs: false,
      setup() {
        const { t } = useI18n();
        return () => h('div', { role: 'status', class: 'wb-loading' }, t('workbench.loading'));
      }
    }),
    errorComponent: defineComponent({
      inheritAttrs: false,
      setup() {
        const { t } = useI18n();
        return () =>
          h('div', { role: 'alert', class: 'wb-loading' }, [
            h('span', t('workbench.failed')),
            h('button', { type: 'button', class: 'wb-command', onClick: retry }, t('workbench.retry'))
          ]);
      }
    })
  });
}
