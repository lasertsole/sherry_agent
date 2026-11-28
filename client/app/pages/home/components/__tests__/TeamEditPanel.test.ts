/** Team editor panel: form fields, save/delete hand-off and session binding. */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createTestingPinia } from '@pinia/testing';
import { setActivePinia } from 'pinia';
import TeamEditPanel from '../TeamEditPanel.vue';
import { useTeamRegistryStore } from '@/stores/team-registry';
import { useExpertRegistryStore } from '@/stores/expert-registry';

const globalStubs = {
  Button: {
    name: 'Button',
    props: ['label', 'icon', 'severity', 'text', 'loading'],
    emits: ['click'],
    template: '<button @click="$emit(\'click\')">{{ label }}<slot /></button>'
  },
  InputText: {
    name: 'InputText',
    props: ['modelValue', 'placeholder', 'disabled'],
    emits: ['update:modelValue'],
    template:
      '<input :value="modelValue" :disabled="disabled" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" />'
  },
  MultiSelect: {
    name: 'MultiSelect',
    props: ['modelValue', 'options'],
    emits: ['update:modelValue'],
    template: '<div data-test="stub-multiselect" />'
  },
  ToggleSwitch: {
    name: 'ToggleSwitch',
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<button data-test="stub-toggle" />'
  }
};

async function mountPanel(payload?: { teamName?: string | null }) {
  const teams = useTeamRegistryStore();
  const experts = useExpertRegistryStore();
  await teams.loadAll();
  await experts.loadAll();
  const wrapper = mount(TeamEditPanel, {
    props: payload ? { payload } : {},
    global: { stubs: globalStubs }
  });
  await flushPromises();
  return { wrapper, teams };
}

beforeEach(() => {
  setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
});

describe('TeamEditPanel.vue', () => {
  it('renders the form in create mode without delete/bind', async () => {
    const { wrapper } = await mountPanel();
    for (const hook of [
      'team-form-name',
      'team-form-description',
      'team-form-host',
      'team-form-members',
      'team-form-reusable'
    ]) {
      expect(wrapper.find(`[data-test="${hook}"]`).exists()).toBe(true);
    }
    expect(wrapper.find('[data-test="team-delete"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="team-bind"]').exists()).toBe(false);
  });

  it('renders delete and bind controls in edit mode', async () => {
    const { wrapper } = await mountPanel({ teamName: 'web-team' });
    expect(wrapper.find('[data-test="team-delete"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="team-bind"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="team-bind-session"]').exists()).toBe(true);
  });

  it('creates a team on save', async () => {
    const { wrapper, teams } = await mountPanel();
    await wrapper.get('[data-test="team-form-name"]').setValue('new-team');
    await wrapper.get('[data-test="team-save"]').trigger('click');
    await flushPromises();
    expect(teams.byName.has('new-team')).toBe(true);
  });
});
