/**
 * The directory switch owns its failure contract: 409 is a plan conflict, not
 * a generic request failure. The standard JSON bridge would collapse it into
 * a toast plus null, so this test pins the raw-transport behaviour instead.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({ fetchApiRaw: vi.fn() }));
vi.mock('~/composables/requestApi', () => api);

import { ProjectSwitchBlockedError, setProjectDirectory } from '../bridge/session';

function response(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body
  } as Response;
}

describe('bridge/session: setProjectDirectory', () => {
  beforeEach(() => {
    api.fetchApiRaw.mockReset();
  });

  it('sends the binding as a JSON body through the raw transport', async () => {
    api.fetchApiRaw.mockResolvedValueOnce(
      response(200, {
        success: true,
        ok: true,
        directory: '/p/b',
        effective: '/p/b',
        source: 'session',
        pending: false
      })
    );

    const result = await setProjectDirectory('sid-1', '/p/b');

    expect(api.fetchApiRaw).toHaveBeenCalledWith({
      url: '/sessions/project',
      method: 'put',
      contentType: 'application/json',
      body: JSON.stringify({ session_id: 'sid-1', directory: '/p/b' })
    });
    expect(result).toMatchObject({
      ok: true,
      pending: false,
      state: { directory: '/p/b', source: 'session' }
    });
  });

  it('turns a 409 into ProjectSwitchBlockedError with the backend message', async () => {
    api.fetchApiRaw.mockResolvedValueOnce(response(409, { error: 'active_plan', message: 'plan still running' }));

    const pending = setProjectDirectory('sid-1', '/p/b');
    await expect(pending).rejects.toBeInstanceOf(ProjectSwitchBlockedError);
    await expect(pending).rejects.toMatchObject({
      status: 409,
      code: 'active_plan',
      message: 'plan still running'
    });
  });

  it('keeps a usable message when the 409 body is not JSON', async () => {
    api.fetchApiRaw.mockResolvedValueOnce({
      ok: false,
      status: 409,
      json: async () => {
        throw new Error('not json');
      }
    } as unknown as Response);

    await expect(setProjectDirectory('sid-1', '/p/b')).rejects.toThrow(/todolist or taskflow/);
  });

  it('surfaces a 400 validation message as a plain error', async () => {
    api.fetchApiRaw.mockResolvedValueOnce(response(400, { success: false, message: 'directory does not exist' }));

    await expect(setProjectDirectory('sid-1', '/gone')).rejects.toThrow('directory does not exist');
  });
});
