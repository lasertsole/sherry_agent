/**
 * Shared PrimeVue component stubs for the home-shell integration suites.
 *
 * The shell mounts real SFCs but no PrimeVue plugin, so every component the
 * tree renders has to resolve to a stub or Vue warns and drops the element.
 * The four suites used to carry their own copies, which drifted: some lacked
 * Dialog/InputText, and none knew about the session sidebar's SelectButton
 * (view mode / sort). One shared set keeps every suite's stub surface current.
 *
 * The Button stub forwards `title` / `ariaLabel` and `disabled` because the
 * toolbar suites address controls by their accessible label and assert the
 * disabled state; clicks are re-emitted so interactions stay testable.
 */
export const primevueStub = {
  Checkbox: {
    name: 'Checkbox',
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<button class="cb" @click="$emit(\'update:modelValue\', !modelValue)">C</button>'
  },
  Button: {
    name: 'Button',
    // `title` / `aria-label` are deliberately NOT props: they fall through to
    // the root <button> exactly like the real component, so suites can address
    // controls by their accessible label. Declaring ariaLabel as a prop would
    // swallow the attribute instead of rendering it.
    props: ['label', 'icon', 'disabled'],
    emits: ['click'],
    template:
      '<button class="btn" :disabled="disabled" @click="$emit(\'click\')"><i :class="icon"></i><slot /><span>{{ label }}</span></button>'
  },
  SelectButton: {
    name: 'SelectButton',
    props: ['modelValue', 'options', 'optionLabel', 'optionValue', 'allowEmpty'],
    emits: ['update:modelValue'],
    template:
      '<div class="sb"><button v-for="o in options" :key="o[optionValue || \'value\']" class="sb-opt" :data-value="o[optionValue || \'value\']" @click="$emit(\'update:modelValue\', o[optionValue || \'value\'])">{{ o[optionLabel || \'label\'] }}</button></div>'
  },
  Menu: { template: '<div class="mnu"></div>', methods: { toggle() {} } },
  ToggleSwitch: { template: '<span class="ts"></span>' },
  Dialog: { name: 'Dialog', props: ['visible'], template: '<div class="dlg" v-if="visible"><slot /></div>' },
  InputText: {
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<input class="it" :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />'
  },
  ChatInputBox: { template: '<div class="cib"></div>' }
};
