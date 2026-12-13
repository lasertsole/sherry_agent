/**
 * Recovery: the desktop backend-restart command is reachable and reports
 * "not requested" outside the Tauri shell (a browser has no managed process).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const invokeMock = vi.hoisted(() => vi.fn());

vi.mock('@tauri-apps/api/core', () => ({ invoke: invokeMock }));

import { restartBackendProcess } from '../bridge/backend-process';
import { cover } from './helpers/recovery-coverage';

const internals = (globalThis as any).window as any;

beforeEach(() => {
  invokeMock.mockReset();
  internals.__TAURI_INTERNALS__ = {};
});

afterEach(() => {
  delete internals.__TAURI_INTERNALS__;
});

describe('recovery: backend process restart', () => {
  it('invokes restart_backend in the desktop shell', async () => {
    invokeMock.mockResolvedValue(null);

    await expect(restartBackendProcess()).resolves.toBe(true);
    expect(invokeMock).toHaveBeenCalledWith('restart_backend', undefined);

    cover('frontend.tauri.backend_restart_invoke', {
      layer: 'frontend',
      fault: 'managed backend process must be restartable from the UI',
      expected: 'restart_backend is invoked and reported as requested'
    });
  });

  it('is a no-op outside the Tauri runtime', async () => {
    delete internals.__TAURI_INTERNALS__;

    await expect(restartBackendProcess()).resolves.toBe(false);
    expect(invokeMock).not.toHaveBeenCalled();
  });
});
