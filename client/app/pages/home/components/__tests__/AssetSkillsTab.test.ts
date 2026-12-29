/**
 * Asset library skill tab: the central repository is read-only and shows
 * versions; dialogs are stubbed so this pins the list/detail contract.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createTestingPinia } from '@pinia/testing';
import { setActivePinia } from 'pinia';
import AssetSkillsTab from '../asset-library/AssetSkillsTab.vue';

vi.mock('@/composables/bridge/asset-library', () => ({
  listAssetSkills: vi.fn(async () => ({
    skills: [
      {
        name: 'code-review',
        version: '1.2.0',
        version_history: [],
        source_type: 'auto',
        source_expert_id: 'researcher',
        created_at: '',
        updated_at: ''
      }
    ]
  })),
  getAssetSkill: vi.fn(async (name: string) => ({
    skill: {
      name,
      version: '1.2.0',
      version_history: [],
      source_type: 'auto',
      source_expert_id: 'researcher',
      created_at: '',
      updated_at: '',
      files: [],
      skill_md: '# SKILL.md body'
    }
  })),
  sendToAssetLibrary: vi.fn(),
  importFromAssetLibrary: vi.fn(),
  updateSkillVersion: vi.fn(),
  deleteAssetSkill: vi.fn()
}));

const stubs = {
  Button: { name: 'Button', template: '<button><slot /></button>' },
  Dialog: { name: 'Dialog', template: '<div><slot /></div>' },
  ScaffoldSkillDialog: { name: 'ScaffoldSkillDialog', template: '<div />' },
  AddToLibraryDialog: { name: 'AddToLibraryDialog', template: '<div />' },
  ImportSkillDialog: { name: 'ImportSkillDialog', template: '<div />' },
  SkillVersionDialog: { name: 'SkillVersionDialog', template: '<div />' }
};

beforeEach(() => {
  setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
});

describe('AssetSkillsTab.vue', () => {
  it('lists repository skills with their version and shows details on click', async () => {
    const wrapper = mount(AssetSkillsTab, { global: { stubs } });
    await flushPromises();

    expect(wrapper.find('[data-test="asset-skill-code-review"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="asset-skill-version-code-review"]').text()).toBe('v1.2.0');

    await wrapper.get('[data-test="asset-skill-code-review"]').trigger('click');
    await flushPromises();

    expect(wrapper.get('[data-test="asset-skill-detail"]').text()).toContain('# SKILL.md body');
  });
});
