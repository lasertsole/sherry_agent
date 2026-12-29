// https://nuxt.com/docs/api/configuration/nuxt-config
import tailwindcss from '@tailwindcss/vite';
import Aura from '@primevue/themes/aura';
import { definePreset } from '@primevue/themes';

// Keep PrimeVue and teleported overlays on the same root variables as Tailwind.
function scheme(dark: boolean) {
  return {
    primary: {
      color: 'var(--accent)',
      inverseColor: 'var(--on-accent)',
      hoverColor: 'var(--accent-hover)',
      activeColor: 'var(--accent-down)'
    },
    highlight: {
      background: 'var(--selected)',
      focusBackground: 'var(--pressed)',
      color: 'var(--accent)',
      focusColor: 'var(--ink)'
    },
    surface: {
      0: '#ffffff',
      50: '#f7f8f6',
      100: '#eff1ee',
      200: '#e1e4de',
      300: '#c9cec6',
      400: '#aeb4ab',
      500: '#737973',
      600: '#585c58',
      700: '#393b3c',
      800: '#27282a',
      900: '#1d1e20',
      950: '#141414'
    },
    text: { color: 'var(--ink)', hoverColor: 'var(--ink)', mutedColor: 'var(--muted)', hoverMutedColor: 'var(--ink)' },
    content: { background: 'var(--surface)', hoverBackground: 'var(--hover)', borderColor: 'var(--line)' },
    formField: {
      background: dark ? 'var(--raised)' : 'var(--surface)',
      borderColor: 'var(--outline)',
      placeholderColor: 'var(--muted)',
      focusBorderColor: 'var(--accent)',
      color: 'var(--ink)'
    },
    overlay: Object.fromEntries(
      ['select', 'popover', 'modal'].map(key => [
        key,
        { background: 'var(--overlay)', borderColor: 'var(--line)', color: 'var(--ink)' }
      ])
    )
  };
}
const WorkbenchPreset = definePreset(Aura, {
  semantic: {
    primary: {
      50: '#f4faef',
      100: '#e6f5d8',
      200: '#cef1aa',
      300: '#b5ee80',
      400: '#a1e65d',
      500: '#75b837',
      600: '#528d23',
      700: '#356d19',
      800: '#295717',
      900: '#204514',
      950: '#12280a'
    },
    colorScheme: { light: scheme(false), dark: scheme(true) }
  }
});

export default defineNuxtConfig({
  compatibilityDate: '2025-07-15',

  app: {
    head: {
      title: process.env.VITE_APP_NAME,
      link: [{ rel: 'icon', type: 'image/svg+xml', href: '/favicon.svg' }],
      meta: [{ name: 'viewport', content: 'width=device-width, initial-scale=1.0' }]
    }
  },

  // Do not use devtools
  devtools: { enabled: false },
  // Enable SSG
  ssr: false,

  // Colocated test files are compiled by vitest (esbuild, types stripped) and
  // are NOT part of the app's type-check scope: `pnpm typecheck` (vue-tsc -p
  // .nuxt/tsconfig.app.json) keeps checking app sources only.
  typescript: {
    tsConfig: {
      // patterns resolve relative to .nuxt/ (tsconfig.app.json's home)
      exclude: ['../app/**/__tests__/**']
    }
  },

  vite: {
    // Better support for Tauri CLI output
    clearScreen: false,
    // Enable environment variables
    // Additional environment variables can be found at
    // https://v2.tauri.app/reference/environment-variables/
    envPrefix: ['VITE_', 'TAURI_'],
    plugins: [tailwindcss()],
    server: {
      // Tauri requires a consistent port; bind to loopback only so LAN
      // devices cannot reach the dev server
      host: 'localhost',
      port: 3000,
      strictPort: true
    }
  },

  // Import third-party modules
  modules: [
    '@nuxtjs/i18n',
    '@nuxtjs/color-mode',
    '@primevue/nuxt-module',
    '@pinia/nuxt',
    'pinia-plugin-persistedstate/nuxt'
  ],

  // pinia-plugin-persistedstate global config: persist everything uniformly to localStorage
  // (state is restored across browser refreshes and Tauri app restarts)
  piniaPluginPersistedstate: {
    storage: 'localStorage'
  },

  primevue: {
    options: {
      theme: {
        preset: WorkbenchPreset,
        options: {
          // Configure the class name that triggers dark mode
          darkModeSelector: '.dark'
        }
      }
    }
  },

  i18n: {
    // Key point: the 'no_prefix' strategy. Based on this, Nuxt i18n sets __I18N_ROUTING__ to false at the
    // module level, thereby skipping the route-locale-detect middleware (it no longer force-overrides
    // composer.locale with the route-inferred locale on every navigation, and no longer rewrites URLs by
    // cookie). Before, with prefix_except_default, on every refresh/navigation the
    // loadAndSetLocale(detectLocale(route)) middleware would treat the prefix-less /home/:id as
    // defaultLocale(zh) and override the locale, causing "i18n to break after refresh"; moreover, when
    // cookie=en did not match the prefix-less path, it would redirect to /en/home/:id (a route that does
    // not exist). Under no_prefix the URL never carries a prefix and the language is fully delegated to
    // vue-i18n's locale (together with detectBrowserLanguage: false below + app.vue onMounted reading the
    // cookie itself to restore), so the language stays stable after refresh with no redirects.
    strategy: 'no_prefix',
    // Language matching priority: cookie (user preference) > browser language matched against valid
    // locales (zh/en/ja/ko) > English by default. Hence defaultLocale is set to 'en'.
    defaultLocale: 'en',
    langDir: '../app/i18n/locales',
    locales: [
      { code: 'zh', name: '简体中文', file: 'zh.json' },
      { code: 'en', name: 'English', file: 'en.json' },
      { code: 'ja', name: '日本語', file: 'ja.json' },
      { code: 'ko', name: '한국어', file: 'ko.json' }
    ],
    // Fully disable Nuxt i18n's browser language auto-detection/redirect. Combined with the 'no_prefix'
    // strategy, the language state is managed entirely by vue-i18n's locale, restored by app.vue
    // onMounted reading the i18n_locale cookie (or the browser language, fallback zh). This keeps the
    // language stable after refresh, the URL never prefixed, and no redirect ever rewrites the address.
    detectBrowserLanguage: false
  },

  // Colocated test files are compiled by vitest and are never part of the SPA;
  // the release bundle is audited by packaging/check_release.py. docs/ is the
  // VitePress site, not an app source tree.
  ignore: ['**/src-tauri/**', 'docs/**', '**/__tests__/**', '**/*.test.*', '**/*.spec.*'],
  css: ['~/assets/css/main.css', '~/assets/css/workbench.css'],

  // Global directives
  vue: {
    compilerOptions: {
      // Enable directive transforms
      isCustomElement: tag => tag.startsWith('p-')
    }
  },

  // Auto import directives
  imports: {
    dirs: ['~/directives']
  },

  routeRules: {
    // Redirect to the home page by default
    '/': {
      redirect: {
        to: '/home',
        statusCode: 301
      }
    }
  }
});
