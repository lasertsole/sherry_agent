<template>
  <div class="flex flex-col gap-4">
    <p class="m-0 text-xs text-gray-500 dark:text-gray-400">
      {{ t('budget.hint') }}
    </p>

    <div
      v-if="!sessionId"
      class="rounded-lg border border-dashed border-gray-300 dark:border-gray-700 p-4 text-sm text-gray-400 dark:text-gray-500">
      {{ t('budget.noSession') }}
    </div>

    <template v-else>
      <p
        v-if="loadError"
        class="m-0 text-sm text-red-600 dark:text-red-400">
        {{ loadError }}
      </p>

      <div class="flex flex-col gap-3 rounded-lg border border-gray-100 dark:border-gray-800 p-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
            {{ t('budget.title') }}
          </span>
          <span class="flex items-center gap-1">
            <Tag
              v-if="state?.pending"
              :value="t('budget.pending')"
              severity="warn" />
            <Tag
              v-if="state?.limited"
              :value="t('budget.limited')"
              severity="danger" />
          </span>
        </div>

        <div class="flex items-center gap-2">
          <ToggleSwitch
            v-model="unlimited"
            :aria-label="t('budget.unlimited')" />
          <span class="text-sm text-gray-600 dark:text-gray-300">{{ t('budget.unlimited') }}</span>
        </div>

        <!-- Where the cap in force comes from: the app-config default for a
             session that never set one, or this session's own choice. -->
        <small
          class="text-xs text-gray-400 dark:text-gray-500"
          data-test="budget-source">
          {{ state?.inherited ? t('budget.inheritHint', { cap: defaultCapLabel }) : t('budget.ownHint') }}
        </small>

        <div
          v-if="!unlimited"
          class="flex flex-col gap-1">
          <label class="text-xs text-gray-500 dark:text-gray-400">{{ t('budget.cap') }}</label>
          <InputNumber
            v-model="capInput"
            :min="1"
            :use-grouping="false"
            class="w-full"
            :placeholder="t('budget.capPlaceholder')" />
          <small class="text-xs text-gray-400 dark:text-gray-500">{{ t('budget.capHint') }}</small>
        </div>

        <div class="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-500 dark:text-gray-400">
          <span>{{ t('budget.used', { used: formatTokens(state?.used ?? 0), cap: capLabel }) }}</span>
          <span>{{ t('budget.cost', { cost: formatCost(state?.cost ?? 0) }) }}</span>
        </div>

        <ProgressBar
          v-if="state?.cap"
          :value="percent"
          :show-value="false"
          class="h-1.5" />

        <!-- USD hard cap: an optional safety fence on estimated spend, layered
             on top of the token cap (whichever is reached first wins). The
             whole dimension is gated by the app-level master switch. -->
        <div class="flex flex-col gap-1 border-t border-gray-100 dark:border-gray-800 pt-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <span class="text-xs font-semibold text-gray-600 dark:text-gray-300">
              {{ t('budget.usdTitle') }}
            </span>
            <span class="flex items-center gap-1">
              <Tag
                v-if="state?.usd_pending"
                :value="t('budget.usdPending')"
                severity="warn" />
              <Tag
                v-if="state?.usd_limited"
                :value="t('budget.usdLimited')"
                severity="danger" />
            </span>
          </div>
          <template v-if="state?.usd_enabled">
            <div class="flex items-center gap-2">
              <ToggleSwitch
                v-model="usdUnlimited"
                :aria-label="t('budget.usdUnlimited')" />
              <span class="text-xs text-gray-600 dark:text-gray-300">{{ t('budget.usdUnlimited') }}</span>
            </div>
            <div
              v-if="!usdUnlimited"
              class="flex flex-col gap-1">
              <label class="text-xs text-gray-500 dark:text-gray-400">{{ t('budget.usdCap') }}</label>
              <InputNumber
                v-model="usdCapInput"
                :min="0"
                :min-fraction-digits="2"
                :max-fraction-digits="4"
                :use-grouping="false"
                class="w-full"
                :placeholder="t('budget.usdCapPlaceholder')" />
              <small class="text-xs text-gray-400 dark:text-gray-500">{{ t('budget.usdCapHint') }}</small>
            </div>
            <div class="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-500 dark:text-gray-400">
              <span>{{ t('budget.usdUsed', { used: formatCost(state?.cost ?? 0), cap: usdCapLabel }) }}</span>
            </div>
            <ProgressBar
              v-if="state?.usd_cap"
              :value="usdPercent"
              :show-value="false"
              class="h-1.5" />
          </template>
          <small
            v-else
            class="text-xs text-gray-400 dark:text-gray-500"
            data-test="usd-disabled-hint">
            {{ t('budget.usdDisabledHint') }}
          </small>
        </div>
      </div>

      <div class="flex flex-col gap-3 rounded-lg border border-gray-100 dark:border-gray-800 p-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">
            {{ t('budget.turnTitle') }}
          </span>
          <span class="flex items-center gap-1">
            <Tag
              v-if="state?.turn_pending"
              :value="t('budget.turnPending')"
              severity="warn" />
            <Tag
              v-if="state?.turn_limited"
              :value="t('budget.turnLimited')"
              severity="danger" />
          </span>
        </div>

        <p class="m-0 text-xs text-gray-500 dark:text-gray-400">
          {{ t('budget.turnHint') }}
        </p>

        <div class="flex items-center gap-2">
          <ToggleSwitch
            v-model="turnUnlimited"
            :aria-label="t('budget.turnUnlimited')" />
          <span class="text-sm text-gray-600 dark:text-gray-300">{{ t('budget.turnUnlimited') }}</span>
        </div>

        <small
          class="text-xs text-gray-400 dark:text-gray-500"
          data-test="turn-source">
          {{
            state?.inherited_turn ? t('budget.turnInheritHint', { cap: defaultTurnCapLabel }) : t('budget.turnOwnHint')
          }}
        </small>

        <div
          v-if="!turnUnlimited"
          class="flex flex-col gap-1">
          <label class="text-xs text-gray-500 dark:text-gray-400">{{ t('budget.turnCap') }}</label>
          <InputNumber
            v-model="turnCapInput"
            :min="1"
            :use-grouping="false"
            class="w-full"
            :placeholder="t('budget.capPlaceholder')" />
          <small class="text-xs text-gray-400 dark:text-gray-500">{{ t('budget.turnCapHint') }}</small>
        </div>

        <div class="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-500 dark:text-gray-400">
          <span>{{ t('budget.turnUsed', { used: formatTokens(state?.turn_used ?? 0), cap: turnCapLabel }) }}</span>
          <span>{{
            t('budget.turnSplit', {
              main: formatTokens(state?.turn_main_used ?? 0),
              child: formatTokens(state?.turn_child_used ?? 0)
            })
          }}</span>
          <span>{{ t('budget.turnCost', { cost: formatCost(state?.turn_cost ?? 0) }) }}</span>
        </div>

        <ProgressBar
          v-if="state?.turn_cap"
          :value="turnPercent"
          :show-value="false"
          class="h-1.5" />
      </div>

      <div class="flex justify-end gap-2">
        <Button
          :label="t('budget.reset')"
          icon="pi pi-refresh"
          severity="secondary"
          size="small"
          :loading="busy"
          v-debounce:click.500="resetUsage" />
        <Button
          :label="t('budget.save')"
          icon="pi pi-check"
          size="small"
          :loading="busy"
          :disabled="!dirty"
          v-debounce:click.500="saveCap" />
      </div>
    </template>
  </div>
</template>

<script lang="ts" setup>
import { computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/TokenBudgetPanel.json';
// The bridge needs a stable module specifier so tests can vi.mock it (the
// unimport injection is compile-time and leaves bare symbols unmockable), the
// same exception `stores/context-usage.ts` carries.
// eslint-disable-next-line @typescript-eslint/no-restricted-imports
import {
  fetchTokenBudget,
  resetTokenBudgetUsage,
  setTokenBudgetCap,
  type TokenBudgetState
} from '~/composables/bridge/session';
import { logUtil } from '~/utils/log';

/**
 * The session this budget belongs to. Mounted as a session-scoped right-sidebar
 * tab, so it arrives in the tab payload (the way ContextViewerPanel takes its
 * session) rather than as a bare prop.
 */
const props = defineProps<{ payload?: { sessionId?: string } }>();
/** The owning session id ('' when the tab was opened without one). */
const sessionId = String(props.payload?.sessionId || '');
const { t } = useI18n({ useScope: 'local', messages });

const state = ref<TokenBudgetState | null>(null);
const unlimited = ref(true);
const capInput = ref<number | null>(null);
const busy = ref(false);
const loadError = ref('');

/** The cap the panel loaded, used to enable the Save button only on a real edit. */
const original = ref<{ unlimited: boolean; cap: number | null }>({ unlimited: true, cap: null });
const usdUnlimited = ref(true);
const usdCapInput = ref<number | null>(null);
const originalUsd = ref<{ unlimited: boolean; cap: number | null }>({
  unlimited: true,
  cap: null
});
const turnUnlimited = ref(true);
const turnCapInput = ref<number | null>(null);
const originalTurn = ref<{ unlimited: boolean; cap: number | null }>({
  unlimited: true,
  cap: null
});

const capLabel = computed(() =>
  state.value?.cap && state.value.cap > 0 ? formatTokens(state.value.cap) : t('budget.unlimitedShort')
);

const percent = computed(() => {
  const cap = state.value?.cap ?? 0;
  if (cap <= 0) return 0;
  return Math.min(100, Math.round(((state.value?.used ?? 0) / cap) * 100));
});

const usdCapLabel = computed(() =>
  state.value?.usd_cap && state.value.usd_cap > 0 ? formatCost(state.value.usd_cap) : t('budget.usdUnlimitedShort')
);

const usdPercent = computed(() => {
  const cap = state.value?.usd_cap ?? 0;
  if (cap <= 0) return 0;
  return Math.min(100, Math.round(((state.value?.cost ?? 0) / cap) * 100));
});

const turnCapLabel = computed(() =>
  state.value?.turn_cap && state.value.turn_cap > 0 ? formatTokens(state.value.turn_cap) : t('budget.unlimitedShort')
);

const turnPercent = computed(() => {
  const cap = state.value?.turn_cap ?? 0;
  if (cap <= 0) return 0;
  return Math.min(100, Math.round(((state.value?.turn_used ?? 0) / cap) * 100));
});

const dirty = computed(
  () =>
    unlimited.value !== original.value.unlimited ||
    (!unlimited.value && capInput.value !== original.value.cap) ||
    usdUnlimited.value !== originalUsd.value.unlimited ||
    (!usdUnlimited.value && usdCapInput.value !== originalUsd.value.cap) ||
    turnUnlimited.value !== originalTurn.value.unlimited ||
    (!turnUnlimited.value && turnCapInput.value !== originalTurn.value.cap)
);

/**
 * Format a token count with the active locale's group separators.
 * @param value
 */
function formatTokens(value: number): string {
  return Math.max(0, Math.round(value)).toLocaleString();
}

/**
 * Format the estimated spend (the backend reports USD).
 * @param value
 */
function formatCost(value: number): string {
  return `$${Math.max(0, value).toFixed(4)}`;
}

/**
 * Apply a loaded payload to the edit fields and the dirty baseline.
 *
 * The form edits the SESSION's own choice (``session_cap``): null = it inherits
 * the app-config default (that cap is what the source hint shows), 0 =
 * explicitly unlimited, >0 = a cap of its own.
 * @param next
 */
const applyState = (next: TokenBudgetState) => {
  state.value = next;
  const own = next.session_cap;
  const isUnlimited = own === 0 || (own === null && next.cap === null);
  unlimited.value = isUnlimited;
  capInput.value = isUnlimited ? null : (own ?? next.cap);
  original.value = { unlimited: isUnlimited, cap: capInput.value };

  const ownUsd = next.session_usd_cap;
  const usdIsUnlimited = !ownUsd || ownUsd <= 0;
  usdUnlimited.value = usdIsUnlimited;
  usdCapInput.value = usdIsUnlimited ? null : ownUsd;
  originalUsd.value = { unlimited: usdIsUnlimited, cap: usdCapInput.value };

  const ownTurn = next.session_turn_cap;
  const turnIsUnlimited = ownTurn === 0 || (ownTurn === null && next.turn_cap === null);
  turnUnlimited.value = turnIsUnlimited;
  turnCapInput.value = turnIsUnlimited ? null : (ownTurn ?? next.turn_cap);
  originalTurn.value = { unlimited: turnIsUnlimited, cap: turnCapInput.value };
};

/** The app-config default as the source hint shows it (0 → unlimited). */
const defaultCapLabel = computed(() =>
  (state.value?.default_cap ?? 0) > 0 ? formatTokens(state.value!.default_cap) : t('budget.unlimitedShort')
);

/** The app-config per-turn default as the source hint shows it (0 → unlimited). */
const defaultTurnCapLabel = computed(() =>
  (state.value?.default_turn_cap ?? 0) > 0 ? formatTokens(state.value!.default_turn_cap) : t('budget.unlimitedShort')
);

/** Load the current session's budget (the panel can be opened before a session). */
const load = async () => {
  loadError.value = '';
  if (!sessionId) {
    state.value = null;
    return;
  }
  try {
    applyState(await fetchTokenBudget(sessionId));
  } catch (e) {
    logUtil.e('[TokenBudgetPanel] Failed to load budget:', e);
    loadError.value = t('budget.loadError');
  }
};

/**
 * Persist the session's own cap; a mid-turn change is parked for the next turn.
 *
 * Unlimited (the toggle, or an EMPTIED cap field) writes an explicit ``0``:
 * "unlimited even when the app config carries a default". The toggle is the
 * explicit act; clearing the field means the same thing.
 */
const saveCap = async () => {
  if (!sessionId || busy.value) return;
  let cap = 0;
  if (!unlimited.value) {
    const value = capInput.value;
    if (value === null) {
      unlimited.value = true;
    } else if (!Number.isInteger(value) || value <= 0) {
      loadError.value = t('budget.invalidCap');
      return;
    } else {
      cap = value;
    }
  }
  // Only write the USD cap when the app-level switch is on. While off the
  // field is hidden and we must NOT send 0 — that would erase a stored cap the
  // user may want back after re-enabling the switch.
  let usdCapArg: number | null | undefined;
  if (state.value?.usd_enabled) {
    let usdCap = 0;
    if (!usdUnlimited.value) {
      const value = usdCapInput.value;
      if (value === null || value <= 0) {
        usdUnlimited.value = true;
      } else {
        usdCap = value;
      }
    }
    usdCapArg = usdCap;
  }
  let turnCap = 0;
  if (!turnUnlimited.value) {
    const value = turnCapInput.value;
    if (value === null) {
      turnUnlimited.value = true;
    } else if (!Number.isInteger(value) || value <= 0) {
      loadError.value = t('budget.invalidTurnCap');
      return;
    } else {
      turnCap = value;
    }
  }
  busy.value = true;
  loadError.value = '';
  try {
    await setTokenBudgetCap(sessionId, cap, turnCap, usdCapArg);
    await load();
  } catch (e) {
    logUtil.e('[TokenBudgetPanel] Failed to save budget:', e);
    loadError.value = t('budget.saveError');
  } finally {
    busy.value = false;
  }
};

/** Clear USED/COST/LIMITED, preserving the cap. */
const resetUsage = async () => {
  if (!sessionId || busy.value) return;
  busy.value = true;
  loadError.value = '';
  try {
    applyState(await resetTokenBudgetUsage(sessionId));
  } catch (e) {
    logUtil.e('[TokenBudgetPanel] Failed to reset budget usage:', e);
    loadError.value = t('budget.resetError');
  } finally {
    busy.value = false;
  }
};

// The tab is per session (a session-scoped sidebar tab), so the id is fixed for
// this mount: load once.
onMounted(() => {
  void load();
});
</script>
