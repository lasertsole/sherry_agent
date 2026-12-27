/**
 * Isolated app home and model config for one packaged-app run.
 *
 * `XDG_DATA_HOME` is redirected into the run's temp root; the Tauri shell then
 * passes `<root>/XDG_DATA_HOME/com.ema-ai.agent` as `--sherry-home`. Writing
 * `.models` and `sherry.jsonc` before the app starts makes the bundled backend
 * call the local mock model and resolve tool paths against a fixture workspace.
 */
import fs from 'node:fs';
import { execFileSync } from 'node:child_process';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { APP_HOME_DIR } from './env.mjs';

/**
 * @param {{tempRoot: string, mockPort: number}} options
 */
export function seedApp(options) {
  const xdgDataHome = path.join(options.tempRoot, 'XDG_DATA_HOME');
  const appHome = path.join(xdgDataHome, APP_HOME_DIR);
  // The project directory sits at a FIXED host path so the UI's folder picker
  // (which starts at Home) can reach it; the app-data tree stays isolated.
  const workspace = path.join(os.homedir(), 'sherry-e2e-workspace');
  fs.rmSync(workspace, { recursive: true, force: true });
  fs.mkdirSync(appHome, { recursive: true });
  fs.mkdirSync(workspace, { recursive: true });
  const fixture = path.join(workspace, 'e2e-fixture.txt');
  fs.writeFileSync(fixture, 'SHERRY_E2E_FIXTURE\n', 'utf8');
  fs.writeFileSync(path.join(workspace, 'notes.md'), '# E2E Notes\n\nA markdown fixture with **bold** text.\n', 'utf8');
  fs.writeFileSync(path.join(workspace, 'script.py'), 'def greet(name):\n    return f"hello {name}"\n', 'utf8');
  // A real git repo so the Git Graph panel has a branch/commits to render.
  try {
    const run = (args, cwd) => execFileSync('git', args, { cwd });
    run(['init', '-q', '-b', 'main'], workspace);
    run(['-c', 'user.email=e2e@local', '-c', 'user.name=e2e', 'add', '-A'], workspace);
    run(['-c', 'user.email=e2e@local', '-c', 'user.name=e2e', 'commit', '-q', '-m', 'e2e seed'], workspace);
    fs.appendFileSync(path.join(workspace, 'notes.md'), 'dirty line\n', 'utf8');
  } catch {
    // No git on the host: the graph panel exercises its not-a-repo state instead.
  }

  const base = `http://127.0.0.1:${options.mockPort}/v1`;
  const models = {
    MAIN_LLM_PROVIDER: 'openai',
    MAIN_LLM_NAME: 'mock-model',
    MAIN_LLM_API_BASE: base,
    MAIN_LLM_API_KEY: 'e2e-key',
    MAIN_LLM_MAX_TOKEN: 200000,
    MAIN_LLM_MAX_OUTPUT_TOKEN: '',
    MAIN_LLM_ENABLE_THINKING: false,
    AUXILIARY_LLM_MODEL_LOCAL: false,
    AUXILIARY_LLM_PROVIDER: 'openai',
    AUXILIARY_LLM_API_NAME: 'mock-model',
    AUXILIARY_LLM_API_BASE: base,
    AUXILIARY_LLM_API_KEY: 'e2e-key',
    AUXILIARY_LLM_MAX_TOKEN: 200000,
    AUXILIARY_LLM_MAX_OUTPUT_TOKEN: ''
  };
  fs.writeFileSync(path.join(appHome, '.models'), JSON.stringify(models, null, 2) + '\n', 'utf8');
  fs.writeFileSync(
    path.join(appHome, 'sherry.jsonc'),
    JSON.stringify({ project_dir: workspace }, null, 2) + '\n',
    'utf8'
  );

  // F64/F69/F70 read real backend registries. The packaged app boots with a
  // clean app home, so seed the same files/tables the production APIs use.
  const expertsDir = path.join(appHome, 'experts');
  fs.mkdirSync(expertsDir, { recursive: true });
  for (const [name, expert] of Object.entries({
    analyst: {
      description: 'E2E analyst used by the meeting and expert-session stubs',
      persona_prompt: 'You are a precise analyst. Answer with evidence.',
      model: 'mock-model',
      thinking: 'medium',
      functional_role: 'analysis',
      depth: 'leaf',
      skills: [],
      mcp_servers: [],
      tools_allow: [],
      step_timeout_seconds: 0,
      goal_max_turns: 0
    },
    reviewer: {
      description: 'E2E reviewer used by the meeting and expert-session stubs',
      persona_prompt: 'You are a careful reviewer. Flag risks before approval.',
      model: 'mock-model',
      thinking: 'medium',
      functional_role: 'review',
      depth: 'leaf',
      skills: [],
      mcp_servers: [],
      tools_allow: [],
      step_timeout_seconds: 0,
      goal_max_turns: 0
    }
  })) {
    fs.writeFileSync(path.join(expertsDir, `${name}.json`), JSON.stringify(expert, null, 2) + '\n', 'utf8');
  }

  seedRegistryDb(path.join(appHome, 'src', 'data', 'registry.db'));
  return { xdgDataHome, appHome, workspace, fixture };
}

/**
 * Seed the backend registry tables read by /meetings and /subagents/runs.
 * The subagent row also exists in the browser cache (see seedBrowserFixtures)
 * because the run console reads the global Dexie cache, and a fresh packaged
 * app has no API-returned run for the newly created chat session.
 */
function seedRegistryDb(dbPath) {
  fs.mkdirSync(path.dirname(dbPath), { recursive: true });
  const db = new DatabaseSync(dbPath);
  try {
    db.exec('PRAGMA busy_timeout = 5000;');
    db.exec('PRAGMA journal_mode = WAL;');
    db.exec(`
      CREATE TABLE IF NOT EXISTS meetings (
        id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        topic TEXT NOT NULL,
        host_agent_id TEXT NOT NULL DEFAULT 'main',
        participants_json TEXT NOT NULL,
        status INTEGER NOT NULL DEFAULT 0,
        flow_stage TEXT NOT NULL DEFAULT 'requirement_confirmation',
        execution_plan_json TEXT,
        final_summary TEXT,
        iteration_count INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        ended_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS meeting_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        meeting_id TEXT NOT NULL,
        sequence INTEGER NOT NULL,
        speaker_kind TEXT NOT NULL,
        speaker_id TEXT NOT NULL,
        speaker_name TEXT NOT NULL,
        message_role TEXT NOT NULL DEFAULT 'normal',
        content TEXT NOT NULL,
        timestamp INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS subagent_runs (
        run_id TEXT PRIMARY KEY,
        data TEXT NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_meeting_messages_meeting
        ON meeting_messages(meeting_id, sequence);
    `);

    const now = Math.floor(Date.now() / 1000);
    const meetingId = 'e2e-meeting';
    const participants = [
      { agent_id: 'analyst', name: 'analyst', join_order: 0 },
      { agent_id: 'reviewer', name: 'reviewer', join_order: 1 }
    ];
    db.prepare(
      'INSERT OR REPLACE INTO meetings(id, session_id, topic, host_agent_id, participants_json, status, flow_stage, iteration_count, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)'
    ).run(
      meetingId,
      'e2e-seed-session',
      'E2E design review',
      'main',
      JSON.stringify(participants),
      0,
      'discussion',
      1,
      now - 60,
      now
    );
    db.prepare('DELETE FROM meeting_messages WHERE meeting_id = ?').run(meetingId);
    const appendMessage = db.prepare(
      'INSERT INTO meeting_messages(meeting_id, sequence, speaker_kind, speaker_id, speaker_name, message_role, content, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?, ?)'
    );
    for (const message of [
      [1, 'host', 'main', 'main', 'normal', 'Please review the fixture design.', now - 50],
      [2, 'agent', 'analyst', 'analyst', 'summary', 'The fixture exposes the real registries.', now - 40],
      [3, 'agent', 'reviewer', 'reviewer', 'inquiry', 'What happens after a restart?', now - 30],
      [4, 'agent', 'analyst', 'analyst', 'normal', 'The browser cache keeps the run visible.', now - 20]
    ]) {
      appendMessage.run(meetingId, ...message);
    }

    const run = {
      run_id: 'e2e-analyst-run',
      child_session_key: 'agent:subagent:e2e-analyst-run',
      requester_session_key: 'agent:main:session:e2e-seed-session',
      task: 'Analyze the packaged-app fixture',
      task_name: 'E2E analyst run',
      label: 'E2E analyst run',
      agent_id: 'analyst',
      depth: 1,
      role: 'LEAF',
      control_scope: 'NONE',
      generation: 0,
      execution: {
        status: 'terminal',
        started_at: now - 60,
        ended_at: now - 30,
        outcome: { status: 'ok', error: null }
      },
      completion: { required: true, result_text: 'Analysis complete', captured_at: now - 30 },
      delivery: { status: 'delivered', attempt_count: 1, delivered_at: now - 30 }
    };
    db.prepare('INSERT OR REPLACE INTO subagent_runs(run_id, data) VALUES (?, ?)').run(run.run_id, JSON.stringify(run));
  } finally {
    db.close();
  }
}

/**
 * Seed the browser-side Dexie cache used by the Super-Agent console.
 *
 * The backend can only return runs belonging to the chat session created by
 * `ensureSession`, whose id is not known when the app is seeded. The console
 * deliberately reads the global cache first, so writing the same record there
 * exercises the real UI path without spawning a fake agent.
 */
export async function seedBrowserFixtures(ui, sid) {
  const seeded = await ui.executeAsync(
    `
    const callback = arguments[arguments.length - 1];
    const request = indexedDB.open('ema-history-cache');
    let done = false;
    const finish = value => {
      if (done) return;
      done = true;
      callback(Boolean(value));
    };
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains('subagentRuns')) {
        db.createObjectStore('subagentRuns', { keyPath: 'run_id' });
      }
    };
    request.onerror = () => finish(false);
    request.onsuccess = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains('subagentRuns')) {
        db.close();
        finish(false);
        return;
      }
      const tx = db.transaction('subagentRuns', 'readwrite');
      const store = tx.objectStore('subagentRuns');
      const now = Date.now();
      const sid = arguments[0] || 'e2e-seed-session';
      const runs = [
        {
          run_id: 'e2e-analyst-run',
          child_session_key: 'agent:subagent:e2e-analyst-run',
          requester_session_key: 'agent:main:session:' + sid,
          task: 'Analyze the packaged-app fixture',
          task_name: 'E2E analyst run',
          label: 'E2E analyst run',
          agent_id: 'analyst',
          depth: 1,
          role: 'LEAF',
          control_scope: 'NONE',
          generation: 0,
          execution: {
            status: 'terminal',
            outcome: 'ok',
            started_at: String(now - 60000),
            completed_at: String(now - 30000)
          },
          completion: {
            required: true,
            result_text: 'Analysis complete',
            captured_at: String(now - 30000)
          },
          delivery: { status: 'delivered', attempt_count: 1, delivered_at: String(now - 30000) }
        }
      ];
      for (const run of runs) store.put(run);
      tx.oncomplete = () => {
        db.close();
        finish(true);
      };
      tx.onerror = () => {
        db.close();
        finish(false);
      };
    };
  `,
    sid
  );
  if (!seeded) throw new Error('failed to seed subagent run cache');
}
