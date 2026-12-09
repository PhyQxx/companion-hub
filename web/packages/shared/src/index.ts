export interface MailAttachment {
  id: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  expires_at: string;
}

export interface MailDraft {
  id: string;
  content: {
    to: string[];
    cc: string[];
    subject: string;
    body: string;
    attachments?: Array<{ filename: string; size_bytes: number }>;
  };
  digest: string;
  expires_at: string;
  status: string;
  receipt: Record<string, unknown> | null;
}

export interface ConfirmationDraft {
  id: string;
  kind: "calendar_create" | "workflow_save";
  preview: Record<string, unknown>;
  digest: string;
  expires_at: string;
  status: string;
  result: Record<string, unknown> | null;
}

/**
 * @aria/shared：chat 与 admin 前端共用的 API 客户端、WS 客户端与协议类型。
 * 类型与后端 Pydantic 模型一一对应，改动时保持两端同步。
 */

/** 隐私等级：L0 可上云 / L1 常规 / L2 仅本地模型 */
export type PrivacyLevel = "L0" | "L1" | "L2";

/** 聊天端与管理后台共享的基础主题。system 跟随系统，scheduled 按时段切换。 */
export type ThemePreference = "pure-light" | "midnight-violet" | "system" | "scheduled";

export const THEME_STORAGE_KEY = "ariaThemePreference";
export const THEME_CHANNEL_NAME = "ariaThemePreferenceChanged";

export const THEME_OPTIONS: ReadonlyArray<{ value: ThemePreference; label: string }> = [
  { value: "pure-light", label: "纯净明亮" },
  { value: "midnight-violet", label: "静夜紫" },
  { value: "system", label: "跟随系统" },
  { value: "scheduled", label: "定时切换" },
];

/** 定时主题切换边界（HH:MM）：light_time 起用明亮、dark_time 起用深色。 */
export interface ThemeSchedule {
  light_time: string;
  dark_time: string;
}

export const DEFAULT_THEME_SCHEDULE: ThemeSchedule = { light_time: "07:00", dark_time: "19:00" };

export interface StoredThemePreference {
  selection: ThemePreference;
  schedule?: ThemeSchedule;
}

function isValidSchedule(value: unknown): value is ThemeSchedule {
  if (typeof value !== "object" || value === null) return false;
  const schedule = value as Partial<ThemeSchedule>;
  return typeof schedule.light_time === "string" && typeof schedule.dark_time === "string";
}

/** 定时主题按本地时钟解析当前应使用的主题；与后端 schedule_prefers_light 语义一致。 */
export function resolveScheduledTheme(schedule: ThemeSchedule): "pure-light" | "midnight-violet" {
  const now = new Date();
  const minute = now.getHours() * 60 + now.getMinutes();
  const toMinutes = (value: string): number => {
    const [hour, minutePart] = value.split(":");
    return Number(hour) * 60 + Number(minutePart);
  };
  const light = toMinutes(schedule.light_time);
  const dark = toMinutes(schedule.dark_time);
  if (light === dark || Number.isNaN(light) || Number.isNaN(dark)) return "pure-light";
  if (light < dark) return light <= minute && minute < dark ? "pure-light" : "midnight-violet";
  return dark <= minute && minute < light ? "midnight-violet" : "pure-light";
}

export interface UiThemeItem {
  id: string;
  key: string;
  name: string;
  mode: "light" | "dark";
  schema_version: number;
  version: number;
  definition: {
    description?: string;
    swatches?: string[];
    tokens?: Record<string, string>;
  };
  content_hash: string;
  built_in: boolean;
  updated_at: string;
}

export interface UiThemePreference {
  owner: string;
  selection: ThemePreference;
  theme: UiThemeItem;
  appearance_mode: "light" | "dark" | "system" | "scheduled";
  updated_at: string | null;
  schedule: ThemeSchedule | null;
}

const THEME_TOKENS = {
  "pure-light": {
    "--bg": "#f6f8fc", "--panel": "#ffffff", "--panel2": "#f7f9fd", "--control": "#ffffff",
    "--line": "#e3e8f2", "--text": "#172033", "--muted": "#68748a", "--accent": "#4f6df5",
    "--accent-soft": "#eef2ff", "--message-user-bg": "#4864dc", "--danger": "#e24b54", "--success": "#26b873",
    "--shadow": "0 8px 24px rgba(36, 50, 82, 0.06)", "--stage-from": "#f7eef0",
    "--stage-to": "#eef2ff", "--color-scheme": "light",
    "--success-bg": "#e9f8f0", "--success-border": "#bfe8d2", "--success-text": "#168e59",
    "--warning-bg": "#fff7e0", "--warning-border": "#efdba8", "--warning-text": "#8a5a12",
    "--danger-bg": "#fdecea", "--danger-border": "#f0c4bd", "--danger-text": "#c0392b",
    "--info-bg": "#eef2ff", "--info-border": "#d7def0", "--info-text": "#44516a",
    "--ep-mix": "#ffffff",
  },
  "midnight-violet": {
    "--bg": "#0c0e15", "--panel": "#141824", "--panel2": "#1a1f2d", "--control": "#10131d",
    "--line": "#2a3041", "--text": "#e7eaf3", "--muted": "#929caf", "--accent": "#7c8ff5",
    "--accent-soft": "#202944", "--message-user-bg": "#5264cc", "--danger": "#f08da2", "--success": "#6ee7b7",
    "--shadow": "0 16px 36px rgba(0, 0, 0, 0.24)", "--stage-from": "#282035",
    "--stage-to": "#171923", "--color-scheme": "dark",
    "--success-bg": "rgba(110, 231, 183, 0.12)", "--success-border": "rgba(110, 231, 183, 0.35)", "--success-text": "#6ee7b7",
    "--warning-bg": "rgba(242, 192, 120, 0.12)", "--warning-border": "rgba(242, 192, 120, 0.35)", "--warning-text": "#f2c078",
    "--danger-bg": "rgba(240, 141, 162, 0.12)", "--danger-border": "rgba(240, 141, 162, 0.35)", "--danger-text": "#f08da2",
    "--info-bg": "#202944", "--info-border": "#3a466b", "--info-text": "#aebadf",
    "--ep-mix": "#0c0e15",
  },
} as const;

/** 内存态 Storage 兜底：与 Storage 接口兼容，页面内有效、刷新即失。 */
class MemoryStorage implements Storage {
  private readonly values = new Map<string, string>();
  get length(): number { return this.values.size; }
  clear(): void { this.values.clear(); }
  getItem(key: string): string | null { return this.values.has(key) ? this.values.get(key)! : null; }
  key(index: number): string | null { return Array.from(this.values.keys())[index] ?? null; }
  removeItem(key: string): void { this.values.delete(key); }
  setItem(key: string, value: string): void { this.values.set(key, String(value)); }
}

/**
 * 安全的 Web 存储访问：隐私模式或部分国产浏览器沙盒（提示"沙盒存储失败：Class
 * not found"的那类）会让 localStorage/sessionStorage 抛异常，甚至仅在访问
 * 属性时就抛。先做一次探测读写，失败则回退内存实现——页面内功能完整，
 * 刷新后需要重新登录（安装态令牌本就只在 sessionStorage）。
 */
export function safeWebStorage(kind: "local" | "session"): Storage {
  try {
    const storage = kind === "local" ? window.localStorage : window.sessionStorage;
    const probe = "__aria_storage_probe__";
    storage.setItem(probe, "1");
    storage.removeItem(probe);
    return storage;
  } catch {
    return new MemoryStorage();
  }
}

export function readStoredThemePreference(): StoredThemePreference {
  if (typeof localStorage === "undefined") return { selection: "pure-light" };
  let saved: string | null = null;
  try {
    saved = localStorage.getItem(THEME_STORAGE_KEY);
  } catch {
    return { selection: "pure-light" };
  }
  if (!saved) return { selection: "pure-light" };
  // 兼容旧版本存储的纯字符串
  if (!saved.startsWith("{")) {
    return THEME_OPTIONS.some((option) => option.value === saved)
      ? { selection: saved as ThemePreference }
      : { selection: "pure-light" };
  }
  try {
    const parsed = JSON.parse(saved) as { selection?: unknown; schedule?: unknown };
    if (
      typeof parsed.selection === "string" &&
      THEME_OPTIONS.some((option) => option.value === parsed.selection)
    ) {
      const selection = parsed.selection as ThemePreference;
      return {
        selection,
        schedule: selection === "scheduled" && isValidSchedule(parsed.schedule)
          ? (parsed.schedule as ThemeSchedule)
          : undefined,
      };
    }
  } catch {
    /* 损坏的存储回退默认 */
  }
  return { selection: "pure-light" };
}

export function readThemePreference(): ThemePreference {
  return readStoredThemePreference().selection;
}

export function readThemeSchedule(): ThemeSchedule {
  return readStoredThemePreference().schedule ?? DEFAULT_THEME_SCHEDULE;
}

export function applyThemePreference(preference: ThemePreference, schedule?: ThemeSchedule): void {
  if (typeof document === "undefined") return;
  const prefersDark = typeof matchMedia !== "undefined" && matchMedia("(prefers-color-scheme: dark)").matches;
  let resolved: "pure-light" | "midnight-violet";
  if (preference === "system") resolved = prefersDark ? "midnight-violet" : "pure-light";
  else if (preference === "scheduled") resolved = resolveScheduledTheme(schedule ?? readThemeSchedule());
  else resolved = preference;
  const root = document.documentElement;
  root.dataset.themePreference = preference;
  root.dataset.theme = resolved;
  for (const [name, value] of Object.entries(THEME_TOKENS[resolved])) {
    if (name === "--color-scheme") root.style.colorScheme = value;
    else root.style.setProperty(name, value);
  }
}

export function saveThemePreference(preference: ThemePreference, schedule?: ThemeSchedule): void {
  const stored: StoredThemePreference =
    preference === "scheduled" ? { selection: preference, schedule: schedule ?? readThemeSchedule() } : { selection: preference };
  try {
    if (typeof localStorage !== "undefined") localStorage.setItem(THEME_STORAGE_KEY, JSON.stringify(stored));
  } catch {
    // 存储被浏览器沙盒拒绝：仅应用到当前文档，不持久化
  }
  applyThemePreference(preference, stored.schedule);
}

export function broadcastThemePreference(preference: ThemePreference, schedule?: ThemeSchedule): void {
  if (typeof BroadcastChannel === "undefined") return;
  const channel = new BroadcastChannel(THEME_CHANNEL_NAME);
  channel.postMessage({
    selection: preference,
    schedule: preference === "scheduled" ? schedule ?? readThemeSchedule() : undefined,
  });
  channel.close();
}

export function initializeTheme(): () => void {
  const stored = readStoredThemePreference();
  applyThemePreference(stored.selection, stored.schedule);
  if (typeof matchMedia === "undefined") return () => undefined;
  const query = matchMedia("(prefers-color-scheme: dark)");
  const update = () => {
    if (readThemePreference() === "system") applyThemePreference("system");
  };
  query.addEventListener("change", update);
  // 定时主题：每分钟按本地时钟复评切换边界
  const tick = window.setInterval(() => {
    const current = readStoredThemePreference();
    if (current.selection === "scheduled") applyThemePreference("scheduled", current.schedule);
  }, 60_000);
  return () => {
    query.removeEventListener("change", update);
    window.clearInterval(tick);
  };
}

/** 终端 WGS84 临时位置：仅随消息帧在内存中传递，用于工具位置解析，不落库 */
export interface ClientLocationPayload {
  latitude: number;
  longitude: number;
  accuracy_m: number;
}

/**
 * 与服务端 app/tools/intent.py 的查询关键词保持同步：
 * 文本命中时前端才请求/附带定位，避免每条消息都暴露坐标。
 */
const LOCATION_INTENT_TERMS = [
  "位置", "在哪", "定位",
  "天气", "气温", "温度", "下雨", "降雨", "晴天", "阴天", "台风",
  "附近", "最近", "周边", "医院", "药店", "餐厅", "充电站",
  "怎么走", "路线", "导航", "开车去", "步行去", "坐公交",
];

export function matchesLocationIntent(text: string): boolean {
  return LOCATION_INTENT_TERMS.some((term) => text.includes(term));
}

export interface SetupStatus {
  setup_required: boolean;
}

export interface VoiceLatencyMetricSummary {
  count: number;
  p50: number | null;
  p90: number | null;
  max: number | null;
}

export interface VoiceLatencySummary {
  count: number;
  window_size: number;
  asr_ms: VoiceLatencyMetricSummary;
  first_token_ms: VoiceLatencyMetricSummary;
  first_audio_ms: VoiceLatencyMetricSummary;
  total_ms: VoiceLatencyMetricSummary;
  interrupt_ms: VoiceLatencyMetricSummary;
  asr_prefetched_count: number;
  /** P2 投机可行性前置测量（docs/04 §6.4）：句中停顿与 partial 匹配分布 */
  speculation?: {
    streamed_turns: number;
    stable_partial_ms: VoiceLatencyMetricSummary;
    pause_ge_300ms: number;
    pause_ge_600ms: number;
    partial_exact_match: number;
    partial_prefix: number;
    partial_diverged: number;
  };
  targets: {
    completed_turns: number;
    first_audio_samples: number;
    interrupt_samples: number;
    first_audio_p90_ms: number;
    interrupt_p90_ms: number;
  };
  acceptance: {
    completed_turns_ready: boolean;
    first_audio_samples_ready: boolean;
    first_audio_p90_pass: boolean;
    interrupt_samples_ready: boolean;
    interrupt_p90_pass: boolean;
    overall_pass: boolean;
  };
}

export interface VoiceControlEvent {
  type: string;
  conversation_id?: string;
  generation_id?: string;
  turn_id?: string;
  message_id?: string;
  privacy_level?: PrivacyLevel;
  text?: string;
  content?: string;
  delta?: string;
  is_final?: boolean;
  asr_prefetched?: boolean;
  index?: number;
  mime?: string;
  sample_rate?: number;
  provider?: string;
  reason?: string;
  reason_code?: string;
  turn_cancelled?: boolean;
  asr_configured?: boolean;
  asr_runs_local?: boolean | null;
  asr_provider?: string | null;
  tts_configured?: boolean;
  tts_provider_count?: number;
  vad_backend?: string;
  wake_word_configured?: boolean;
  wake_word_backend?: string | null;
  backend?: string;
  amp?: number;
  offset_ms?: number;
  duration_ms?: number;
  sentence_index?: number;
  supported?: {
    format?: string;
    sample_rate?: number;
    channels?: number;
  };
  [key: string]: unknown;
}

export interface RuntimeMeta {
  persona?: {
    version: number;
    content_hash: string;
    name: string;
  };
  avatar?: {
    instance_id: string;
    pack_id: string;
    name: string;
    engine: "static" | "live2d" | "vrm" | "abstract";
    customization: Record<string, unknown>;
    assets: {
      thumbnail?: string;
      emotions?: Record<string, string>;
      model?: string;
    };
  };
  location_policy?: {
    tools_enabled: boolean;
    precise: "ask_each_time" | "allow_session";
  };
}

export interface AvatarChoice {
  instance_id: string;
  pack_id: string;
  name: string;
  engine: "static" | "live2d" | "vrm" | "abstract";
  status: string;
  is_current: boolean;
  customization: Record<string, unknown>;
  manifest: {
    assets?: { thumbnail?: string; emotions?: Record<string, string>; model?: string };
    runtime?: { adapter?: string; core_required?: boolean; network_access?: boolean };
    [key: string]: unknown;
  };
}

export type AriaLive2DHandle = {
  destroy?: () => void;
  setLipSync?: (value: number) => void;
  setSpeaking?: (active: boolean) => void;
  setExpression?: (expression: string) => boolean;
  setEmotion?: (emotion: string) => void;
  playMotion?: (group: string, index?: number) => boolean;
} | void;
export interface AriaLive2DRuntime {
  mount: (
    canvas: HTMLCanvasElement,
    options: { modelUrl: string; transparent: boolean },
  ) => AriaLive2DHandle | Promise<AriaLive2DHandle>;
}

declare global {
  interface Window { AriaLive2DRuntime?: AriaLive2DRuntime }
}

let live2DRuntimeLoad: Promise<AriaLive2DRuntime | null> | null = null;

/** Load an optional, locally installed Cubism adapter without bundling licensed Core files. */
export function ensureLive2DRuntime(): Promise<AriaLive2DRuntime | null> {
  if (typeof window === "undefined" || typeof document === "undefined") return Promise.resolve(null);
  if (window.AriaLive2DRuntime) return Promise.resolve(window.AriaLive2DRuntime);
  if (live2DRuntimeLoad) return live2DRuntimeLoad;
  live2DRuntimeLoad = new Promise((resolve) => {
    let settled = false;
    const script = document.createElement("script");
    script.src = "/api/v1/avatar-live2d-runtime/runtime.js";
    script.async = true;
    script.dataset.ariaLive2dRuntime = "true";
    const finish = (runtime: AriaLive2DRuntime | null) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timeout);
      window.removeEventListener("aria-live2d-runtime-ready", onReady);
      window.removeEventListener("aria-live2d-runtime-error", onError);
      if (!runtime) {
        script.remove();
        live2DRuntimeLoad = null;
      }
      resolve(runtime);
    };
    const onReady = () => finish(window.AriaLive2DRuntime ?? null);
    const onError = () => finish(null);
    const timeout = window.setTimeout(onError, 20_000);
    window.addEventListener("aria-live2d-runtime-ready", onReady);
    window.addEventListener("aria-live2d-runtime-error", onError);
    script.onerror = onError;
    script.onload = () => {
      if (window.AriaLive2DRuntime) finish(window.AriaLive2DRuntime);
    };
    document.head.appendChild(script);
  });
  return live2DRuntimeLoad;
}

export interface SystemHealth {
  modules?: Record<string, { state: string; reason_code: string | null }>;
  status: string;
  version: string;
  persona?: {
    version: number;
    content_hash: string;
    name: string;
  };
}

export interface SessionUser {
  id: string;
  display_name: string;
  role?: string;
  username?: string | null;
}

export interface AuthSession {
  access_token: string;
  token_type: string;
  expires_at: string;
  user: SessionUser;
}

export interface Conversation {
  id: string;
  user_id: string;
  title: string | null;
  status: string;
  last_seq: number;
  created_at: string;
  last_active_at: string;
}

export interface ChatMessage {
  id: string;
  conversation_id: string;
  turn_id: string;
  seq: number;
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  privacy_level: string;
  generation_id: string | null;
  decision_meta: Record<string, unknown> | null;
  created_at: string;
}

export interface AgentReplyControl {
  text: string;
  tts_text: string;
  emotion: string;
  expressions: string[];
  actions: Array<Record<string, string>>;
  parse_status?: string;
}

export interface LocationCandidate {
  name: string;
  adcode?: string;
}

export type ToolPresentation =
  | { kind: "location_ambiguous"; tool_name: string; candidates: LocationCandidate[] }
  | {
      kind: "weather"; provider: string; cache_hit: boolean; fetched_at?: string | null;
      report_time?: string | null; location?: { name?: string; adcode?: string } | null;
      current?: { weather?: string; temperature_c?: number; humidity_percent?: number; wind?: string | null } | null;
      forecast?: Array<{ date?: string; day_weather?: string; night_weather?: string; low_c?: number; high_c?: number }>;
    }
  | {
      kind: "nearby"; provider: string; cache_hit: boolean; fetched_at?: string | null;
      origin?: { name?: string; adcode?: string } | null; rank_by?: string;
      results: Array<{ name?: string; address?: string; category?: string; distance_m?: number;
        duration_s?: number | null; distance_basis?: string; navigation_uri?: string }>;
    }
  | {
      kind: "route"; provider: string; cache_hit: boolean; fetched_at?: string | null;
      origin?: string; destination?: string; mode?: string; distance_m?: number;
      duration_s?: number | null; steps?: string[]; navigation_uri?: string;
    };

/** PC-02：计划步骤（对齐 ActionStepView 前端所需子集） */
export interface ActionPlanStep {
  arguments: Record<string, unknown>;
  confirmation_policy: string;
  position: number;
  action_id: string;
  status: string;
  risk: string;
  verification_status: string;
  reason_code: string | null;
}

/** PC-02：计划执行进度（对齐 ActionPlanView 前端所需子集） */
export interface ActionPlanProgress {
  expires_at: string;
  updated_at: string;
  id: string;
  title: string | null;
  status: string;
  cancel_requested: boolean;
  cancel_reason: string | null;
  reason_code: string | null;
  steps: ActionPlanStep[];
}

export interface SocketEvent {
  proto_version: number;
  stream: string;
  seq: number | null;
  event_id: string;
  type: string;
  generation_id: string | null;
  sent_at: string;
  payload: {
    message?: ChatMessage;
    delta?: string;
    delta_index?: number;
    agent_reply?: AgentReplyControl;
    reason_code?: string;
    user_id?: string;
    expires_at?: string;
    count?: number;
    after_seq?: number;
    next_after_seq?: number;
    has_more?: boolean;
    [key: string]: unknown;
  };
}

/** 后端返回非 2xx 时抛出；message 已尽量展开 detail/reason_code */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export interface VoiceSocketHandlers {
  onEvent: (event: VoiceControlEvent) => void;
  onAudio: (chunk: ArrayBuffer) => void;
  onClose: (code: number) => void;
}

export interface VoiceSocketConnectOptions {
  /** 连续对话（电话模式）：麦克风常开，跳过唤醒词门，说话即打断。 */
  continuous?: boolean;
}

/**
 * 语音 WebSocket 客户端：鉴权后发送 voice.hello，并以 voice.ready
 * 作为会话建立成功信号。二进制帧为当前 voice.sentence 的音频分片。
 */
export class VoiceSocket {
  private socket: WebSocket | null = null;

  constructor(
    private url: string,
    private token: string,
    private handlers: VoiceSocketHandlers,
  ) {}

  connect(
    conversationId: string,
    privacyLevel: PrivacyLevel,
    location?: ClientLocationPayload | null,
    options?: VoiceSocketConnectOptions,
  ): Promise<void> {
    return new Promise((resolve, reject) => {
      const socket = new WebSocket(this.url);
      socket.binaryType = "arraybuffer";
      this.socket = socket;
      let ready = false;
      socket.onopen = () => {
        socket.send(JSON.stringify({ type: "authenticate", access_token: this.token }));
        socket.send(JSON.stringify({
          type: "voice.hello",
          conversation_id: conversationId,
          privacy_level: privacyLevel,
          ...(location ? { location } : {}),
          ...(options?.continuous ? { continuous: true } : {}),
          format: "pcm_s16le",
          sample_rate: 16_000,
          channels: 1,
        }));
      };
      socket.onmessage = (frame) => {
        if (typeof frame.data === "string") {
          const event = JSON.parse(frame.data) as VoiceControlEvent;
          if (event.type === "voice.ready" && !ready) {
            ready = true;
            resolve();
          }
          this.handlers.onEvent(event);
          return;
        }
        if (frame.data instanceof ArrayBuffer) {
          this.handlers.onAudio(frame.data);
          return;
        }
        if (frame.data instanceof Blob) {
          void frame.data.arrayBuffer().then((data) => this.handlers.onAudio(data));
        }
      };
      socket.onerror = () => {
        if (!ready) reject(new Error("voice_websocket_error"));
      };
      socket.onclose = (event) => {
        if (!ready) reject(new Error(`voice_closed_${event.code}`));
        this.handlers.onClose(event.code);
      };
    });
  }

  private sendJson(frame: Record<string, unknown>) {
    if (this.socket?.readyState !== WebSocket.OPEN) return;
    this.socket.send(JSON.stringify(frame));
  }

  beginUtterance() {
    this.sendJson({ type: "utterance.begin" });
  }

  endUtterance() {
    this.sendJson({ type: "utterance.end" });
  }

  submitText(text: string, location?: ClientLocationPayload | null) {
    this.sendJson({
      type: "text.submit",
      text,
      ...(location ? { location } : {}),
    });
  }

  interrupt() {
    this.sendJson({ type: "interrupt" });
  }

  sendPcm(chunk: ArrayBuffer) {
    if (this.socket?.readyState !== WebSocket.OPEN) return;
    this.socket.send(chunk);
  }

  close() {
    this.socket?.close(1000);
    this.socket = null;
  }
}

/**
 * 展开后端错误响应的 detail 字段：
 * 字符串直接透传；{reason_code} 对象取其码；FastAPI 422 的校验错误
 * 数组逐条转为「字段路径: 原因」，避免界面只显示裸的 HTTP 状态码。
 */
function describeDetail(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object") {
    const reasonCode = (detail as { reason_code?: unknown }).reason_code;
    if (typeof reasonCode === "string" && reasonCode) return reasonCode;
    if (Array.isArray(detail)) {
      const lines = detail.map((item) => {
        if (!item || typeof item !== "object") return String(item);
        const { loc, msg } = item as { loc?: unknown; msg?: unknown };
        const path = Array.isArray(loc) ? loc.filter((part) => part !== "body").join(".") : "";
        const text = typeof msg === "string" ? msg.replace(/^Value error,\s*/, "") : JSON.stringify(item);
        return path ? `${path}: ${text}` : text;
      });
      if (lines.length) return lines.join("；");
    }
  }
  return fallback;
}

/** 错误统一文案：Error 取其 message，其余用调用方兜底文案 */
export function errorMessageOf(error: unknown, fallback = "操作失败"): string {
  return error instanceof Error ? error.message : fallback;
}

/**
 * 错误提示包装：执行 fn，失败时经 onError 通知统一文案并返回 null。
 * onError 由 UI 层注入（如 ElMessage.error），shared 不依赖具体组件库。
 */
export async function withErrorToast<T>(
  fn: () => Promise<T>,
  onError: (message: string) => void,
  fallback = "操作失败",
): Promise<T | null> {
  try {
    return await fn();
  } catch (error) {
    onError(errorMessageOf(error, fallback));
    return null;
  }
}

/** 聊天侧 REST 客户端：身份、会话与消息（不含管理端点） */
export interface SafetyAlertItem {
  id: string;
  rule_id: string;
  entity_id: string;
  message: string;
  status: string;
  level: number;
  created_at: string;
  expires_at: string;
}

export interface RunGoal {
  scope: string;
  status: string;
  required: number;
  passed: number;
  pending: number;
  failed: number;
  inconclusive: number;
  criteria: Array<{ kind: string; source_id: string; status: string; validation_level: string; reason_code: string | null }>;
}

export interface ModelCostSummary {
  coverage: "recorded_budgeted_model_calls";
  validation: "estimate_not_provider_bill";
  timezone: "UTC";
  period_start: string;
  period_end: string;
  currencies: { currency: string | null; charged_micros: string; estimated_calls: number;
    reserved_calls: number; unknown_calls: number; unpriced_calls: number }[];
}

export interface TaskRun {
  goal: RunGoal | null;
  id: string;
  conversation_id: string | null;
  status: string;
  state_version: number;
  cancel_epoch: number;
  privacy_level: string;
  config_version: number | null;
  persona_version: number | null;
  created_at: string;
  updated_at: string;
  job_ids: string[];
  plan_ids: string[];
  budget_summary: {
    max_tool_attempts: number;
    tool_attempts: number;
    unknown_tool_calls: number;
    unsettled_tool_calls: number;
    enabled: boolean;
    max_llm_attempts: number;
    max_tokens: number;
    llm_attempts: number;
    charged_tokens: number;
    unsettled_calls: number | null;
    unknown_usage_calls: number | null;
  } | null;
  action_outcomes: Array<{
    plan_id: string;
    step_id: string;
    outcome: {
      execution_status: string;
      side_effect_state: string;
      validation_status: string;
      validation_level: string;
      retry_class: string;
      reason_code: string | null;
      evidence_refs: Array<{ kind: string; source_id: string }>;
    };
  }>;
}

export interface TaskRunEvent {
  event_id: string;
  seq: number;
  kind: string;
  schema_version: number;
  payload: Record<string, unknown>;
  privacy_level: string;
  occurred_at: string;
}

export class ChatApi {
  private static unauthorizedHandlers = new Set<(path: string) => void>();

  /** 会话过期钩子：任一实例收到 401 时触发全部订阅者；返回 dispose 用于组件卸载解绑。 */
  static subscribeUnauthorized(handler: (path: string) => void): () => void {
    ChatApi.unauthorizedHandlers.add(handler);
    return () => {
      ChatApi.unauthorizedHandlers.delete(handler);
    };
  }

  constructor(private baseUrl = "") {}

  /** 统一请求封装：附加 JSON 头与 Bearer 令牌，统一错误展开 */
  private async request<T>(path: string, init: RequestInit, token?: string): Promise<T> {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      ...(init.headers as Record<string, string> | undefined),
    };
    if (token) headers.Authorization = `Bearer ${token}`;
    const response = await fetch(`${this.baseUrl}${path}`, { ...init, headers });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 401 && token) {
        for (const handler of ChatApi.unauthorizedHandlers) handler(path);
      }
      const detail = (body as { detail?: unknown }).detail;
      throw new ApiError(response.status, describeDetail(detail, `HTTP ${response.status}`));
    }
    return body as T;
  }

  googleCalendarStatus(token: string) {
    return this.request<{ configured: boolean; connected: boolean }>(
      "/api/v1/calendar/google/status", { method: "GET" }, token,
    );
  }

  authorizeGoogleCalendar(token: string) {
    return this.request<{ authorize_url: string }>(
      "/api/v1/calendar/google/authorize", { method: "GET" }, token,
    );
  }

  disconnectGoogleCalendar(token: string) {
    return this.request<{ removed: boolean }>(
      "/api/v1/calendar/google/token", { method: "DELETE" }, token,
    );
  }

  listRuns(token: string, before?: string) {
    const query = before ? `?before_id=${encodeURIComponent(before)}` : "";
    return this.request<TaskRun[]>(`/api/v1/runs${query}`, { method: "GET" }, token);
  }

  modelCosts(token: string) {
    return this.request<ModelCostSummary>("/api/v1/runs/costs", { method: "GET" }, token);
  }

  getRun(token: string, id: string) {
    return this.request<TaskRun>(`/api/v1/runs/${encodeURIComponent(id)}`, { method: "GET" }, token);
  }

  runEvents(token: string, id: string, afterSeq = 0) {
    return this.request<TaskRunEvent[]>(
      `/api/v1/runs/${encodeURIComponent(id)}/events?after_seq=${afterSeq}`, { method: "GET" }, token,
    );
  }

  cancelRun(token: string, id: string) {
    return this.request<TaskRun>(`/api/v1/runs/${encodeURIComponent(id)}/cancel`, { method: "POST" }, token);
  }

  authStatus() {
    return this.request<SetupStatus>("/api/v1/auth/status", { method: "GET" });
  }

  health() {
    return this.request<SystemHealth>("/healthz", { method: "GET" });
  }

  runtimeMeta(token?: string | null) {
    return this.request<RuntimeMeta>("/api/v1/meta/runtime", { method: "GET" }, token ?? undefined);
  }

  setup(password: string, adminToken: string, displayName = "主人") {
    return this.request<AuthSession>("/api/v1/auth/setup", {
      method: "POST",
      body: JSON.stringify({ password, display_name: displayName }),
      headers: { Authorization: `Bearer ${adminToken}` },
    });
  }

  login(password: string, username?: string | null) {
    return this.request<AuthSession>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify(username ? { username, password } : { password }),
    });
  }

  setPassword(token: string, newPassword: string, currentPassword?: string | null) {
    return this.request<Record<string, never>>(
      "/api/v1/auth/password",
      {
        method: "POST",
        body: JSON.stringify(
          currentPassword
            ? { new_password: newPassword, current_password: currentPassword }
            : { new_password: newPassword },
        ),
      },
      token,
    );
  }

  me(token: string) {
    return this.request<{ session_id: string; expires_at: string; user: SessionUser }>(
      "/api/v1/auth/me",
      { method: "GET" },
      token,
    );
  }

  /** SSO 登录通道探测（无鉴权）：失败或不启用一律回落 enabled=false */
  async ssoStatus(): Promise<{ enabled: boolean }> {
    const response = await fetch(`${this.baseUrl}/api/v1/auth/sso/status`);
    if (!response.ok) return { enabled: false };
    return (await response.json()) as { enabled: boolean };
  }

  logout(token: string) {
    return this.request<Record<string, never>>("/api/v1/auth/logout", {
      method: "POST",
    }, token);
  }

  listMailDrafts(token: string) {
    return this.request<MailDraft[]>("/api/v1/mail/drafts", { method: "GET" }, token);
  }

  mailDraftAction(token: string, id: string, action: "confirm" | "cancel", digest: string) {
    return this.request<MailDraft>(`/api/v1/mail/drafts/${id}/${action}`, {
      method: "POST", ...(action === "confirm" ? { body: JSON.stringify({ digest }) } : {}),
    }, token);
  }

  async listMailAttachments(token: string): Promise<MailAttachment[]> {
    return this.request<MailAttachment[]>("/api/v1/mail/attachments", { method: "GET" }, token);
  }

  async uploadMailAttachment(token: string, file: File): Promise<MailAttachment> {
    // multipart 不能带 JSON Content-Type（浏览器需要自动生成 boundary）
    const body = new FormData();
    body.append("file", file);
    const response = await fetch(`${this.baseUrl}/api/v1/mail/attachments`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = (payload as { detail?: unknown }).detail;
      throw new ApiError(response.status, describeDetail(detail, `HTTP ${response.status}`));
    }
    return payload as MailAttachment;
  }

  async discardMailAttachment(token: string, id: string): Promise<void> {
    await this.request<void>(`/api/v1/mail/attachments/${id}`, { method: "DELETE" }, token);
  }

  listConfirmationDrafts(token: string, kind: "calendar" | "workflows") {
    return this.request<ConfirmationDraft[]>(`/api/v1/${kind}/drafts`, { method: "GET" }, token);
  }

  confirmationDraftAction(
    token: string,
    kind: "calendar" | "workflows",
    id: string,
    action: "confirm" | "cancel",
    digest: string,
  ) {
    return this.request<ConfirmationDraft>(`/api/v1/${kind}/drafts/${id}/${action}`, {
      method: "POST", ...(action === "confirm" ? { body: JSON.stringify({ digest }) } : {}),
    }, token);
  }

  listSafetyAlerts(token: string) {
    return this.request<SafetyAlertItem[]>("/api/v1/safety/alerts", { method: "GET" }, token);
  }

  ackSafetyAlert(token: string, alertId: string) {
    return this.request<SafetyAlertItem>(`/api/v1/safety/alerts/${alertId}/ack`, {
      method: "POST",
    }, token);
  }

  listConversations(token: string, status: "active" | "archived" = "active") {
    return this.request<Conversation[]>(`/api/v1/chat/conversations?status=${status}`, { method: "GET" }, token);
  }

  listActionPlans(token: string, activeOnly = false, beforeId?: string) {
    const query = new URLSearchParams({ active_only: String(activeOnly), limit: "100" });
    if (beforeId) query.set("before_id", beforeId);
    return this.request<ActionPlanProgress[]>(`/api/v1/cognition/action-plans?${query}`, { method: "GET" }, token);
  }

  confirmActionPlan(token: string, id: string) {
    return this.request<ActionPlanProgress>(`/api/v1/cognition/action-plans/${id}/confirm`, { method: "POST" }, token);
  }

  executeActionPlan(token: string, id: string) {
    return this.request<ActionPlanProgress>(`/api/v1/cognition/action-plans/${id}/execute`, { method: "POST" }, token);
  }

  /** PC-02：拉取计划执行详情（目标/步骤/进度/证据状态） */
  getActionPlan(token: string, planId: string) {
    return this.request<ActionPlanProgress>(
      `/api/v1/cognition/action-plans/${planId}`,
      { method: "GET" },
      token,
    );
  }

  /** PC-02：立即停止执行中的计划（执行中为协作式停止） */
  cancelActionPlan(token: string, planId: string, reason = "user_cancelled") {
    return this.request<ActionPlanProgress>(
      `/api/v1/cognition/action-plans/${planId}/cancel`,
      { method: "POST", body: JSON.stringify({ reason }) },
      token,
    );
  }

  createConversation(token: string, title: string | null) {
    return this.request<Conversation>("/api/v1/chat/conversations", {
      method: "POST",
      body: JSON.stringify({ title }),
    }, token);
  }

  deleteConversation(token: string, conversationId: string) {
    return this.request<{ ledger_id: number; deleted_memory_ids: number[] }>(
      `/api/v1/chat/conversations/${conversationId}`,
      { method: "DELETE" },
      token,
    );
  }

  archiveConversation(token: string, conversationId: string) {
    return this.request<Conversation>(
      `/api/v1/chat/conversations/${conversationId}/archive`,
      { method: "POST" }, token,
    );
  }

  restoreConversation(token: string, conversationId: string) {
    return this.request<Conversation>(
      `/api/v1/chat/conversations/${conversationId}/restore`,
      { method: "POST" }, token,
    );
  }

  listMessages(token: string, conversationId: string, afterSeq?: number, limit?: number) {
    const params = new URLSearchParams();
    if (afterSeq !== undefined) params.set("after_seq", String(afterSeq));
    if (limit !== undefined) params.set("limit", String(limit));
    const query = params.size ? `?${params.toString()}` : "";
    return this.request<ChatMessage[]>(
      `/api/v1/chat/conversations/${conversationId}/messages${query}`,
      { method: "GET" },
      token,
    );
  }

  themePreference(token: string) {
    return this.request<UiThemePreference>("/api/v1/ui/preferences", { method: "GET" }, token);
  }

  updateThemePreference(token: string, selection: ThemePreference, schedule?: ThemeSchedule) {
    const body: { selection: ThemePreference; light_time?: string; dark_time?: string } = { selection };
    if (selection === "scheduled" && schedule) {
      body.light_time = schedule.light_time;
      body.dark_time = schedule.dark_time;
    }
    return this.request<UiThemePreference>("/api/v1/ui/preferences", {
      method: "PUT",
      body: JSON.stringify(body),
    }, token);
  }

  listAvatars(token: string) {
    return this.request<AvatarChoice[]>("/api/v1/avatars", { method: "GET" }, token);
  }

  switchAvatar(token: string, instanceId: string) {
    return this.request<AvatarChoice>("/api/v1/avatars/current", {
      method: "PUT",
      body: JSON.stringify({ instance_id: instanceId }),
    }, token);
  }

  pushVapidKey(token: string) {
    return this.request<{ enabled: boolean; public_key: string | null }>(
      "/api/v1/push/vapid-key",
      { method: "GET" },
      token,
    );
  }

  pushSubscribe(
    token: string,
    subscription: { endpoint: string; keys: { p256dh: string; auth: string } },
  ) {
    return this.request<{ endpoint: string }>("/api/v1/push/subscribe", {
      method: "POST",
      body: JSON.stringify(subscription),
    }, token);
  }

  pushUnsubscribe(token: string, endpoint: string) {
    return this.request<void>(
      "/api/v1/push/unsubscribe",
      { method: "POST", body: JSON.stringify({ endpoint }) },
      token,
    );
  }
}

/** 管理端 REST 客户端：令牌保存在实例上（来自 sessionStorage） */
export class AdminApi {
  constructor(
    public baseUrl = "",
    public token = "",
  ) {}

  async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers: Record<string, string> = { ...(init.headers as Record<string, string> | undefined) };
    if (!(init.body instanceof FormData)) headers["Content-Type"] = "application/json";
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    const response = await fetch(`${this.baseUrl}${path}`, { ...init, headers });
    if (!response.ok) {
      const body = (await response.json().catch(() => ({}))) as { detail?: unknown };
      throw new ApiError(response.status, describeDetail(body.detail, `HTTP ${response.status}`));
    }
    if (response.status === 204) return {} as T;
    return (await response.json()) as T;
  }

  /** SSO 登录通道探测（无鉴权）：失败或不启用一律回落 enabled=false */
  async ssoStatus(): Promise<{ enabled: boolean }> {
    const response = await fetch(`${this.baseUrl}/api/v1/auth/sso/status`);
    if (!response.ok) return { enabled: false };
    return (await response.json()) as { enabled: boolean };
  }

  /** 全量数据导出下载：返回 JSON 文件 blob，错误展开与 request 一致 */
  async exportDataBlob(): Promise<Blob> {
    const headers: Record<string, string> = {};
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    const response = await fetch(`${this.baseUrl}/api/v1/admin/data/export`, { headers });
    if (!response.ok) {
      const body = (await response.json().catch(() => ({}))) as { detail?: unknown };
      throw new ApiError(response.status, describeDetail(body.detail, `HTTP ${response.status}`));
    }
    return response.blob();
  }
}

export interface ChatSocketHandlers {
  onEvent: (event: SocketEvent) => void;
  onClose: (code: number) => void;
}

/**
 * 聊天 WebSocket 客户端：封装 authenticate 首帧、发送/取消/补拉帧
 * 与服务端事件的回调分发。断线重连策略由调用方决定。
 */
export class ChatSocket {
  private socket: WebSocket | null = null;

  constructor(
    private url: string,
    private token: string,
    private handlers: ChatSocketHandlers,
  ) {}

  /** 建立连接并完成 5 秒内的 authenticate 首帧鉴权，成功后 resolve */
  connect(): Promise<void> {
    return new Promise((resolve, reject) => {
      const socket = new WebSocket(this.url);
      this.socket = socket;
      let authenticated = false;
      socket.onopen = () => {
        socket.send(JSON.stringify({ type: "authenticate", access_token: this.token }));
      };
      socket.onmessage = (frame) => {
        const event = JSON.parse(String(frame.data)) as SocketEvent;
        if (event.type === "auth.accepted") {
          authenticated = true;
          resolve();
        }
        this.handlers.onEvent(event);
      };
      socket.onerror = () => {
        if (!authenticated) reject(new Error("websocket_error"));
      };
      socket.onclose = (event) => {
        if (!authenticated) reject(new Error(`closed_${event.code}`));
        this.handlers.onClose(event.code);
      };
    });
  }

  send(frame: Record<string, unknown>) {
    if (this.socket?.readyState !== WebSocket.OPEN) return;
    this.socket.send(JSON.stringify(frame));
  }

  sendMessage(
    conversationId: string,
    text: string,
    privacyLevel: PrivacyLevel,
    location?: ClientLocationPayload | null,
  ) {
    this.send({
      type: "message.send",
      conversation_id: conversationId,
      text,
      privacy_level: privacyLevel,
      ...(location ? { location } : {}),
    });
  }

  cancel(generationId: string) {
    this.send({ type: "turn.cancel", generation_id: generationId });
  }

  sync(conversationId: string, afterSeq: number) {
    this.send({ type: "sync.request", conversation_id: conversationId, after_seq: afterSeq });
  }

  close() {
    this.socket?.close(1000);
    this.socket = null;
  }
}
