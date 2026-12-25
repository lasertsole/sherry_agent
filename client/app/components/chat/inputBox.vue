<template>
  <div
    class="root"
    :class="{ 'drag-over': isDragOver }"
    tabindex="-1"
    @dragover.prevent="onDragOver"
    @dragleave.prevent="onDragLeave"
    @drop.prevent="onDrop">
    <div
      class="inputBox"
      :contenteditable="!disabled"
      :aria-disabled="disabled"
      role="textbox"
      aria-multiline="true"
      :aria-label="t('chatInput.placeholder')"
      :placeholder="placeholderText"
      ref="inputDom"
      @input.stop="inputFunc($event)"
      @keydown.stop="onComposerKeydown"></div>

    <div class="sendActions">
      <!-- Discoverable entry for everything the composer can attach or insert:
          the media/file pickers and the same skill/command pickers as `$` / `/`. -->
      <Button
        v-if="!disabled"
        icon="pi pi-plus"
        class="insert-trigger"
        text
        rounded
        severity="secondary"
        :aria-label="t('chatInput.insertTrigger')"
        :title="t('chatInput.insertTrigger')"
        v-debounce:click.300="toggleInsertMenu" />
      <Popover ref="insertMenuRef">
        <div class="insert-menu">
          <!-- Media uploads (merged from the toolbar's former MediaMenu + the
               generic file attachment): one entry point for everything the + can
               attach, above the `$` / `/` shortcut entries. Hidden on surfaces
               without an attachment pipeline (the side chat keeps only the file
               reference + trigger shortcuts). -->
          <template v-if="mediaUploads">
            <button
              type="button"
              class="insert-item"
              :aria-label="t('chatInput.uploadImage')"
              @click="uploadImageFromMenu">
              <span
                class="pi pi-image"
                aria-hidden="true" />
              <span>{{ t('chatInput.uploadImage') }}</span>
            </button>
            <button
              type="button"
              class="insert-item"
              :aria-label="t('chatInput.uploadAudio')"
              @click="uploadAudioFromMenu">
              <span
                class="pi pi-volume-up"
                aria-hidden="true" />
              <span>{{ t('chatInput.uploadAudio') }}</span>
            </button>
            <button
              type="button"
              class="insert-item"
              :aria-label="t('chatInput.uploadVideo')"
              @click="uploadVideoFromMenu">
              <span
                class="pi pi-video"
                aria-hidden="true" />
              <span>{{ t('chatInput.uploadVideo') }}</span>
            </button>
            <div
              class="insert-menu-divider"
              role="separator"></div>
          </template>
          <!-- Files: the OS picker (ZCode's hidden-input pattern), not the
               left-sidebar tree. Typing `@` still opens the mention picker. -->
          <button
            type="button"
            class="insert-item"
            :aria-label="t('chatInput.uploadFile')"
            @click="openFilesFromMenu">
            <span
              class="pi pi-paperclip"
              aria-hidden="true" />
            <span>{{ t('chatInput.uploadFile') }}</span>
          </button>
          <button
            type="button"
            class="insert-item"
            @click="openSkillsFromMenu">
            <span class="pi pi-bolt" />
            <span>{{ t('chatInput.skillShortcut') }}</span>
            <code>$</code>
          </button>
          <button
            type="button"
            class="insert-item"
            @click="openCommandsFromMenu">
            <span class="pi pi-slash" />
            <span>{{ t('chatInput.commandShortcut') }}</span>
            <code>/</code>
          </button>
        </div>
      </Popover>
      <!-- Voice input: mic → record → transcribe → insert at the caret (the
          button owns the recording state machine; the transcript comes back
          through `transcript` and is inserted by this composer). -->
      <VoiceRecordButton
        :disabled="disabled"
        @transcript="insertVoiceText" />
      <!-- Stop: only while generating; Send stays enabled/clickable while streaming —
          the backend queues the new message (queued frame) instead of rejecting it -->
      <Button
        v-if="sending"
        v-debounce:click.300="() => emit('stop')"
        :label="t('chatInput.stop')"
        class="stop"
        severity="danger" />
      <Button
        v-debounce:click.500="handleSend"
        :label="t(sending ? 'workbench.queue' : 'chatInput.send')"
        class="send"
        :title="sendTitle"
        :disabled="!sendingAllowed || disabled" />
    </div>

    <InputTriggerPanel
      v-if="triggerKind"
      ref="triggerPanelRef"
      :kind="triggerKind"
      :query="triggerQuery"
      :anchor="triggerAnchor"
      :session-id="sessionId"
      @select="onTriggerSelect"
      @close="closeTrigger" />
  </div>
</template>

<script lang="ts" setup>
import { computed, nextTick, onMounted, watch, type ShallowRef } from 'vue';
import { isEmpty } from 'lodash-es';
import { useI18n } from 'vue-i18n';
// Type-only: the mention helpers themselves are auto-imported composable
// exports (the repo's `no-restricted-imports` rule keeps value imports out of
// components).
import type { FileMentionPayload } from '~/composables/use-file-mention';
import VoiceRecordButton from './VoiceRecordButton.vue';

const { t } = useI18n();

/** Whether an AI reply is currently being generated (controls the stop button; sending while streaming stays allowed — the backend enqueues the new message) */
const props = withDefaults(defineProps<Props>(), {
  sending: false,
  disabled: false,
  disabledText: '',
  sessionId: '',
  mediaUploads: true
});

interface Props {
  sending?: boolean;
  /** Whether input is forbidden (e.g. while a HITL request awaits approval, blocking manual input/sending) */
  disabled?: boolean;
  /** Placeholder text shown in the disabled state (e.g. "Waiting for approval…") */
  disabledText?: string;
  /** Current session, used for workspace-scoped custom commands. */
  sessionId?: string;
  /**
   * Whether the + menu offers the image / audio / video uploads. Off for
   * surfaces without a pending-media tray (the side chat): the entries would
   * emit into nothing.
   */
  mediaUploads?: boolean;
}

const emit = defineEmits<{
  /** Send a message; the payload is plain text content */
  (e: 'send', text: string): void;
  /** Stop the current AI reply generation */
  (e: 'stop'): void;
  /** The + menu's upload entries: the page owns the hidden inputs and pickers. */
  (e: 'uploadImage'): void;
  (e: 'uploadAudio'): void;
  (e: 'uploadVideo'): void;
  /** Generic file attachment (the + menu's "add file" entry). */
  (e: 'uploadFile'): void;
}>();

/** Input area DOM */
const inputDom: ShallowRef<HTMLElement | null> = useTemplateRef('inputDom');

/** Insert (+ button) popover, and the `$`/`/` candidate panel it can open. */
const insertMenuRef = useTemplateRef<{
  toggle?: (event: Event, target?: HTMLElement) => void;
  hide?: () => void;
}>('insertMenuRef');
const triggerPanelRef = useTemplateRef<{
  move: (delta: number) => void;
  selectActive: () => void;
  close: () => void;
}>('triggerPanelRef');

/** `$` / `/` picker state + insertion (the + menu opens the same two pickers). */
const { triggerKind, triggerQuery, triggerAnchor, openTrigger, closeTrigger, syncTriggerFromCaret, onTriggerSelect } =
  useComposerTrigger({ inputDom, isDisabled: () => props.disabled });

/** Workspace-file drop: highlight the composer and insert a mention chip. */
const { isDragOver, onDragOver, onDragLeave, onDrop } = useComposerFileDrop({
  insert: payload => insertFileMention(inputDom.value, payload)
});

/**
 * Insert a mention chip programmatically (the file tree's "Add to chat",
 * relayed by the page as a mitt event). Also places the caret so the user can
 * keep typing right after the chip.
 * @param payload The referenced workspace entry.
 */
function addFileMention(payload: FileMentionPayload): void {
  if (props.disabled) return;
  insertFileMention(inputDom.value, payload);
}

/**
 * Insert a quoted-selection chip programmatically (the chat transcript's
 * right-click menu). The full text stays in the chip's attribute; the visible
 * label is only a preview.
 * @param text The selected text.
 * @param source A localized "from X" label for the chip's tooltip.
 */
function addQuoteChip(text: string, source?: string): void {
  if (props.disabled) return;
  insertQuoteChip(inputDom.value, text, source || t('chat.selection.quoteTooltip'));
}

/**
 * Controlled draft content (two-way bound from the parent via `v-model:draft`).
 *
 * The parent (per-session ChatPage) writes the session's draft back when switching sessions,
 * so each session's unsent input content is preserved under KeepAlive caching.
 */
const draft = defineModel<string>('draft', { default: '' });

/** Whether sending is allowed (non-empty draft; sending during an ongoing generation is allowed — the backend queues it) */
const sendingAllowed = computed(() => !isEmpty(draft.value));

/**
 * Input placeholder text. Disabled wins over everything (the box is not
 * editable then, so inviting the user to type would be a lie); otherwise a
 * running turn shows the queue hint — typing IS allowed and the message is
 * queued behind it — and the idle state shows the default hint.
 */
const placeholderText = computed(() => {
  if (props.disabled) return props.disabledText || t('chatInput.placeholder');
  if (props.sending) return t('chatInput.queueHint');
  return t('chatInput.placeholder');
});

/**
 * Writes the given text into the input DOM and syncs the controlled draft (used to fill in a
 * "switched question" while browsing history with the up/down keys). Directly assigning `textContent`
 * loses the cursor and resets the existing content (full selection replaced), which matches the
 * "switch question" semantics — replacing the whole entry. autoSend is not triggered during browsing.
 * @param text
 */
function writeDraftToInput(text: string): void {
  if (inputDom.value) {
    inputDom.value.textContent = text;
    // Move the cursor to the end so the user can keep editing or press Enter to send directly
    try {
      const range = document.createRange();
      const sel = window.getSelection();
      range.selectNodeContents(inputDom.value);
      range.collapse(false);
      sel?.removeAllRanges();
      sel?.addRange(range);
      inputDom.value.focus();
    } catch {
      /* Ignore cursor positioning errors; they do not affect writing the text */
    }
  }
  draft.value = text;
}

/** ↑/↓/Esc question-history browser (the sent-questions cache). */
const { handleKeyArrowUp, handleKeyArrowDown, handleKeyEscape, recordQuestion, clearHistory } = useComposerHistory({
  draft,
  blocked: () => props.sending || props.disabled,
  writeDraft: writeDraftToInput
});

function toggleInsertMenu(event: Event): void {
  // The click arrives through v-debounce, i.e. AFTER dispatch: `currentTarget`
  // is already null, so pass the persistent `target` explicitly or PrimeVue
  // would have nothing to anchor the popup to.
  insertMenuRef.value?.toggle?.(event, (event.target as HTMLElement | null) ?? undefined);
}

/**
 * Close the + menu, then (once its dismiss animation/overlay is gone) open the
 * matching picker. The ordering matters: opening the picker from inside the
 * click that hides the Popover used to race the overlay, which swallowed the
 * panel's first click — hide first, await one tick, then open.
 * @param kind
 */
async function closeMenuAndOpenTrigger(kind: 'skill' | 'slash'): Promise<void> {
  insertMenuRef.value?.hide?.();
  await nextTick();
  openTrigger(kind);
}

function uploadImageFromMenu(): void {
  insertMenuRef.value?.hide?.();
  emit('uploadImage');
}

function uploadAudioFromMenu(): void {
  insertMenuRef.value?.hide?.();
  emit('uploadAudio');
}

function uploadVideoFromMenu(): void {
  insertMenuRef.value?.hide?.();
  emit('uploadVideo');
}

async function openSkillsFromMenu(): Promise<void> {
  await closeMenuAndOpenTrigger('skill');
}

async function openCommandsFromMenu(): Promise<void> {
  await closeMenuAndOpenTrigger('slash');
}

/** Files: open the OS file picker (ZCode's hidden-input pattern), not the sidebar tree. */
function openFilesFromMenu(): void {
  insertMenuRef.value?.hide?.();
  emit('uploadFile');
}

/** Input callback: strip contenteditable markup, keeping only plain text for validation
 * @param event
 */
function inputFunc(event: Event): void {
  if (!(event instanceof InputEvent)) {
    return;
  }

  const target = event.target as HTMLElement;
  // The DRAFT is the plain-text projection of the composer: a mention chip
  // contributes the `@path` it carries, never its visible label — otherwise
  // the draft model (validation, history, cross-session restore) would hold a
  // string the user never meant to send.
  const text = extractTextForSend(target);

  // When only blank lines/newlines remain, clear the inner content to avoid leftover <br>
  if (isEmpty(text) || text.trim() === '') {
    target.innerHTML = '';
    draft.value = '';
  } else {
    draft.value = text.trim();
  }
  syncTriggerFromCaret(target);
}

/**
 * The composer's shortcut dispatch.
 *
 * The chords come from the shortcut table (rebindable in Menu → System Settings), so
 * the element carries ONE handler instead of compile-time key modifiers: a
 * chord that matches is applied and its default prevented; everything else
 * falls through to the browser (typing, Shift+Enter's newline, caret movement
 * once the history chord has been rebound away from the arrows).
 * @param event
 */
function onComposerKeydown(event: KeyboardEvent): void {
  // The picker owns navigation while it is open; printable keys still reach the
  // composer so the query keeps updating through `inputFunc`.
  if (triggerKind.value && triggerPanelRef.value && !event.isComposing) {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      triggerPanelRef.value.move(1);
      return;
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault();
      triggerPanelRef.value.move(-1);
      return;
    }
    if (event.key === 'Enter') {
      event.preventDefault();
      triggerPanelRef.value.selectActive();
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      closeTrigger();
      return;
    }
  }
  if (matchesBinding(event, 'send-message')) {
    event.preventDefault();
    handleKeyEnter(event);
    return;
  }
  if (matchesBinding(event, 'history-prev')) {
    event.preventDefault();
    handleKeyArrowUp();
    return;
  }
  if (matchesBinding(event, 'history-next')) {
    event.preventDefault();
    handleKeyArrowDown();
    return;
  }
  if (matchesBinding(event, 'cancel-input')) {
    event.preventDefault();
    handleKeyEscape();
  }
}

/** Send-button tooltip: the label plus the LIVE chord (follows a rebind). */
const sendTitle = computed(() => {
  const keys = effectiveKeys('send-message');
  return keys ? `${t('chatInput.send')} (${formatCombo(keys)})` : t('chatInput.send');
});

/**
 * Enter sends (without Shift); Shift+Enter keeps the line break
 * @param event
 */
function handleKeyEnter(event: KeyboardEvent): void {
  if (event.shiftKey) return; // Shift+Enter inserts a line break
  handleSend();
}

/** Send: validate → record history → clear the input area → emit the text upward.
 *  Gating note: `sending` no longer blocks the send — while the agent is streaming the backend
 *  enqueues the new message and reports it back as a `queued` frame (queue badge in [sid].vue). */
function handleSend(): void {
  if (!sendingAllowed.value || props.disabled) return;
  // The DRAFT is only the plain-text projection; mention chips carry their
  // `@path` in the DOM, so the send path reads the element itself.
  const text = extractTextForSend(inputDom.value).trim();
  if (isEmpty(text)) return;

  recordQuestion(text);
  clearInput();
  emit('send', text);
}

/** Clear the input area */
function clearInput(): void {
  if (inputDom.value) inputDom.value.innerHTML = '';
  draft.value = '';
}

/**
 * Syncs the external draft into the contenteditable input area.
 *
 * Called by the parent when switching sessions (KeepAlive restore) to render the session's cached
 * draft text back into the input box. Writes only when the input area is empty, to avoid
 * overwriting content the user is currently typing.
 */
function syncDraftToDom(): void {
  if (!inputDom.value) return;
  if (draft.value && extractTextForSend(inputDom.value).trim() !== draft.value) {
    inputDom.value.textContent = draft.value;
  }
}

// When the parent writes the draft via v-model:draft, sync it into the input DOM
watch(draft, () => syncDraftToDom());

// Sync once after the component mounts (onMounted also fires on KeepAlive restore)
onMounted(() => {
  syncDraftToDom();
});

watch(
  () => props.disabled,
  disabled => {
    if (disabled) closeTrigger();
  }
);

/**
 * Insert transcribed voice text at the caret (plain text — no chip), with the
 * same flow as the mention chip's insertion: caret-in-composer range insert,
 * append-at-end fallback, then one synthetic input event so `inputFunc` syncs
 * the draft model. Newlines inside a transcript survive both the DOM (they are
 * part of the text node) and `extractTextForSend`.
 * @param text The transcript to drop into the composer.
 */
function insertVoiceText(text: string): void {
  if (props.disabled || !inputDom.value || !text) return;
  const node = document.createTextNode(text);
  const selection = window.getSelection();
  const range =
    selection && selection.rangeCount > 0 && inputDom.value.contains(selection.getRangeAt(0).commonAncestorContainer)
      ? selection.getRangeAt(0)
      : null;
  if (range) {
    range.deleteContents();
    range.insertNode(node);
    range.setStartAfter(node);
    range.collapse(true);
    selection?.removeAllRanges();
    selection?.addRange(range);
  } else {
    inputDom.value.appendChild(node);
  }
  inputDom.value.focus();
  inputDom.value.dispatchEvent(new InputEvent('input', { bubbles: true }));
}

defineExpose({
  clearHistory,
  addFileMention,
  addQuoteChip,
  insertVoiceText,
  // Edit mode prefills the composer and wants the caret ready: the same
  // write-and-focus path the ↑ history browser uses.
  setDraftText: writeDraftToInput
});
</script>

<style lang="scss" scoped>
@use 'sass:math';
@use '@/common.scss' as common;

.root {
  height: 100%;
  width: 100%;
  position: relative;
  // As a flex item of the parent (a fixed-height h-40 flex container), this must be shrinkable to keep the fixed height;
  // overflow hidden compounds the clipping, preventing excess content from pushing the outer page taller.
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;

  > .inputBox {
    // Takes the parent's remaining height; min-height:0 allows shrinking, and combined with overflow-y:auto enables internal scrolling,
    // so no matter how much content there is, it only scrolls and never pushes the input area/page taller.
    flex: 1;
    min-height: 0;
    width: 100%;
    box-sizing: border-box;
    outline: none;
    overflow-wrap: anywhere;
    font-size: 15px;
    line-height: 1.65;
    padding: 12px 16px;
    overflow-y: auto;

    // contenteditable placeholder (implemented via a pseudo-element)
    &:empty::before {
      content: attr(placeholder);
      color: var(--muted);
      pointer-events: none;
    }
  }

  // A workspace file is hovering the composer: the dashed outline names the
  // drop target (the mention chip is inserted at the caret on drop).
  &.drag-over > .inputBox {
    outline: 1px dashed var(--accent);
    outline-offset: -2px;
    background-color: color-mix(in srgb, var(--accent) 6%, transparent);
  }

  // One inline file reference: an atomic chip the caret skips over. The
  // visible label is the icon + file name; the text it stands for (`@path`)
  // lives in its `data-file-path` and is spliced back in on send.
  :deep(.file-mention-chip) {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    padding: 0 0.375rem;
    margin: 0 0.125rem;
    border-radius: 0.375rem;
    background-color: color-mix(in srgb, var(--accent) 12%, transparent);
    color: var(--accent);
    font-size: 0.75rem;
    line-height: 1.4;
    white-space: nowrap;
    user-select: none;
    cursor: default;
  }

  // A quoted selection: the same atomic shape as a file mention, tinted as a
  // quote; its `data-quote-text` turns into a blockquote on send.
  :deep(.text-quote-chip) {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    padding: 0 0.375rem;
    margin: 0 0.125rem;
    border-radius: 0.375rem;
    background-color: color-mix(in srgb, var(--accent) 7%, transparent);
    border-left: 2px solid var(--accent);
    color: var(--accent);
    font-size: 0.75rem;
    line-height: 1.4;
    max-width: 20rem;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    user-select: none;
    cursor: default;
  }

  // Send/stop buttons cluster: pinned bottom-right; the stop button (rendered only while
  // generating) sits left of the always-present send button via flex layout
  > .sendActions {
    position: absolute;
    right: 0.5rem;
    bottom: 0.5rem;
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }
}

/* Insert-menu lives in a PrimeVue Popover teleported to <body>, so its styles
   must be global to escape this component's scoped attribute. */
:global(.insert-menu) {
  display: flex;
  min-width: 12rem;
  flex-direction: column;
  padding: 0.25rem;
}

:global(.insert-menu .insert-item) {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  border: 0;
  border-radius: 0.35rem;
  background: transparent;
  padding: 0.45rem 0.6rem;
  text-align: left;
  cursor: pointer;
}

:global(.insert-menu .insert-item:hover) {
  background: color-mix(in srgb, var(--p-primary-color, #0ea5e9) 14%, transparent);
}

:global(.insert-menu .insert-item code) {
  margin-left: auto;
  border-radius: 0.25rem;
  /* Follow the item's own text colour instead of a fixed surface tint: the
     surface-100 variable stayed light inside the teleported Popover body in dark
     mode, which read as a white box next to the dark menu. */
  background: color-mix(in srgb, currentColor 12%, transparent);
  padding: 0 0.3rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.72rem;
  /* Let the shortcut tag recede behind the entry's label. */
  opacity: 0.7;
}

/* Separates the attachment group (image / audio / video / file) from the
   trigger shortcuts ($ / /). */
:global(.insert-menu .insert-menu-divider) {
  height: 1px;
  margin: 4px 0;
  background: var(--gray-light, #eef0f3);
}
</style>
