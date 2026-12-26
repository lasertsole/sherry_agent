/**
 * Compile-time contract for the Rust `#[tauri::command]` surface declared in
 * `client/src-tauri/src/lib.rs::generate_handler!`.
 *
 * `invokeNative` stays string-compatible (browser fallback paths and tests pass
 * ad-hoc names), so this map is a type-level reference for the 17 registered
 * commands: their argument shapes and return types. The generated TS DTOs live
 * in `~/types/backend/` (ts-rs). When adding a Rust command, add a row here so
 * the TS call site gets argument/return checking.
 */
import type { ChatChunk } from '~/types/backend/ChatChunk';
import type { ChatRequest } from '~/types/backend/ChatRequest';
import type { StopRequest } from '~/types/backend/StopRequest';
import type { ClearSessionRequest } from '~/types/backend/ClearSessionRequest';
import type { HistoryMessage } from '~/types/backend/HistoryMessage';
import type { HistoryRequest } from '~/types/backend/HistoryRequest';
import type { PromptFileResponse } from '~/types/backend/PromptFileResponse';
import type { PromptFilePayload } from '~/types/backend/PromptFilePayload';
import type { AppInfo } from '~/types/backend/AppInfo';
import type { HealthStatus } from '~/types/backend/HealthStatus';
import type { CudaSupport } from '~/types/backend/cuda-support';
import type { CudaPackStatus } from '~/types/backend/cuda-pack-status';

/** Argument + return shapes for every Rust command registered in `lib.rs`. */
export interface TauriCommandMap {
  agent_chat: { args: { request: ChatRequest }; result: ChatChunk[] };
  agent_stop: { args: { request: StopRequest }; result: void };
  session_clear: { args: { request: ClearSessionRequest }; result: void };
  session_history: { args: { request: HistoryRequest }; result: HistoryMessage[] };
  system_prompt_read: { args: Record<string, never>; result: PromptFileResponse };
  system_prompt_read_template: { args: { payload: { lang: string | null } }; result: PromptFileResponse };
  system_prompt_write: { args: { payload: PromptFilePayload }; result: void };
  system_prompt_update: { args: { payload: PromptFilePayload }; result: void };
  system_info: { args: Record<string, never>; result: AppInfo };
  system_health: { args: Record<string, never>; result: HealthStatus };
  cuda_support: { args: Record<string, never>; result: CudaSupport };
  cuda_pack_status: { args: Record<string, never>; result: CudaPackStatus };
  download_cuda_pack: { args: Record<string, never>; result: void };
  remove_cuda_pack: { args: Record<string, never>; result: void };
  restart_backend: { args: Record<string, never>; result: void };
  close_ack: { args: Record<string, never>; result: void };
  quit_app: { args: Record<string, never>; result: void };
}

/** Union of the registered command names. */
export type TauriCommandName = keyof TauriCommandMap;

/** A command name accepting any string so browser-fallback / test callers stay valid. */
export type TauriCommandLike = TauriCommandName | (string & {});
