/**
 * Asset library skill repository bridge (`/asset-library/skills` endpoints).
 *
 * Skills enter the repository explicitly from an agent's skill panel and are
 * imported back as copies — the repository never auto-syncs into an agent.
 */

export interface AssetSkillVersion {
  version: string;
  at: string;
  action: 'created' | 'updated' | 'manual';
  source: string;
}

/** A repository entry as returned by the backend. */
export interface AssetSkillInfo {
  name: string;
  version: string;
  version_history: AssetSkillVersion[];
  source_type: 'auto' | 'third_party';
  source_expert_id: string;
  created_at: string;
  updated_at: string;
}

export interface AssetSkillDetail extends AssetSkillInfo {
  skill_md: string;
  files: { path: string; name: string }[];
}

export async function listAssetSkills(): Promise<{ skills: AssetSkillInfo[] }> {
  return fetchApiPayload<{ skills: AssetSkillInfo[] }>({
    url: '/asset-library/skills',
    method: 'get'
  });
}

export async function getAssetSkill(name: string): Promise<{ skill: AssetSkillDetail }> {
  return fetchApiPayload<{ skill: AssetSkillDetail }>({
    url: `/asset-library/skills/${encodeURIComponent(name)}`,
    method: 'get'
  });
}

export async function sendToAssetLibrary(payload: {
  name: string;
  source_type: 'auto' | 'third_party';
  source_expert_id?: string | null;
}): Promise<{ success: boolean; skill?: AssetSkillInfo; message?: string }> {
  return fetchApiPayload<{ success: boolean; skill?: AssetSkillInfo; message?: string }>({
    url: '/asset-library/skills',
    opts: payload,
    method: 'post'
  });
}

export async function importFromAssetLibrary(payload: {
  names: string[];
  target_expert_id?: string | null;
  target_category: 'auto' | 'third_party';
}): Promise<{ success: boolean; skills?: AssetSkillInfo[]; message?: string }> {
  return fetchApiPayload<{ success: boolean; skills?: AssetSkillInfo[]; message?: string }>({
    url: '/asset-library/skills/import',
    opts: payload,
    method: 'post'
  });
}

export async function updateSkillVersion(
  name: string,
  version: string
): Promise<{ success: boolean; skill?: AssetSkillInfo; message?: string }> {
  return fetchApiPayload<{ success: boolean; skill?: AssetSkillInfo; message?: string }>({
    url: `/asset-library/skills/${encodeURIComponent(name)}/version`,
    opts: { version },
    method: 'put'
  });
}

export async function deleteAssetSkill(name: string): Promise<{ success: boolean }> {
  return fetchApiPayload<{ success: boolean }>({
    url: `/asset-library/skills/${encodeURIComponent(name)}`,
    method: 'delete'
  });
}
