<script setup lang="ts">
import { useDraftGuard } from "../composables/useDraftGuard";
import PageHeader from "../components/ui/PageHeader.vue";
import DataTable from "../components/ui/DataTable.vue";
import { computed, inject, onActivated, onMounted, ref, watch } from "vue";
import { AdminApi } from "@aria/shared";
import { ElMessage } from "element-plus";
import { useRoute } from "vue-router";
import { withToast, withToastStatus } from "../toast";

type ModelKind = "text" | "vision" | "image_generation" | "video_generation";

interface HubContextTokenizer { id: string; sha256: string; safety_multiplier: number; protocol_reserve_tokens: number }

interface HubModel {
  context_tokenizer?: HubContextTokenizer | null;
  name?: string;
  kind?: ModelKind;
  provider: string;
  model: string;
  enabled: boolean;
  runs_local: boolean;
  max_privacy_level: string;
  base_url: string;
  secret_ref?: string | null;
  secret_value?: string | null;
  supports_json_mode?: boolean;
  supports_tool_calling?: boolean;
  thinking_mode?: "provider_default" | "enabled" | "disabled";
  timeout_ms?: number;
  max_retries?: number;
  max_tokens?: number | null;
  max_context_tokens?: number;
  admin_probe_cost_currency?: string | null;
  admin_probe_request_cost_ceiling?: string | number | null;
  input_cost_per_million?: number | null;
  output_cost_per_million?: number | null;
  cost_currency?: string | null;
  request_cost_ceiling?: string | number | null;
  query_cost_ceiling?: string | number | null;
}

function setNativeTokenizer(enabled: string | number | boolean) {
  const model = draft.value.models[activeModelTab.value];
  if (model) model.context_tokenizer = enabled ? { id: "", sha256: "", safety_multiplier: 1.25, protocol_reserve_tokens: 256 } : null;
}

function selectModel(index: number) {
  activeModelTab.value = index;
  editMode.value = "visual";
  connectionTest.value = null;
}

function localModelsProbeUrl(baseUrl: string): string {
  try {
    const url = new URL(baseUrl);
    return `${url.protocol}//${url.host}/api/v1/models`;
  } catch {
    return "http://127.0.0.1:1234/api/v1/models";
  }
}

async function testModelConnection() {
  const model = draft.value.models[activeModelTab.value];
  if (!model) return;
  if (!model.base_url.trim()) {
    ElMessage.warning("请先填写 Base URL");
    return;
  }
  if (!model.model.trim()) {
    ElMessage.warning("请先填写模型名");
    return;
  }
  testingConnection.value = true;
  connectionTest.value = null;
  const result = await withToastStatus(
    () => api.request<ModelConnectionTestResult>("/api/v1/admin/config/models/test", {
      method: "POST",
      body: JSON.stringify({ endpoint_name: activeModelTab.value, endpoint: draftModelToEndpoint(model) }),
    }),
    (message) => emit("status", message, true),
    "连接测试失败",
  );
  testingConnection.value = false;
  if (result === null) return;
  connectionTest.value = result;
  if (!result.ok) {
    ElMessage.error(`连接失败：${result.message}`);
  } else if (result.model_available === false || result.model_loaded === false) {
    ElMessage.warning(result.message);
  } else {
    ElMessage.success(result.message);
  }
}

function draftModelToEndpoint(m: DraftModel): HubModel {
  const endpoint: HubModel = {
    enabled: m.enabled,
    kind: m.kind,
    provider: m.provider,
    model: m.model,
    base_url: m.base_url,
    runs_local: m.runs_local,
    max_privacy_level: m.max_privacy_level,
    supports_json_mode: m.supports_json_mode,
    supports_tool_calling: m.supports_tool_calling,
    thinking_mode: m.thinking_mode,
    timeout_ms: m.timeout_ms,
    max_retries: m.max_retries,
    max_tokens: m.max_tokens ?? null,
    max_context_tokens: m.max_context_tokens,
    admin_probe_cost_currency: m.admin_probe_cost_currency.trim().toUpperCase() || null,
    admin_probe_request_cost_ceiling: m.admin_probe_request_cost_ceiling.trim() || null,
    input_cost_per_million: m.input_cost_per_million ?? null,
    output_cost_per_million: m.output_cost_per_million ?? null,
    cost_currency: m.cost_currency.trim().toUpperCase() || null,
    request_cost_ceiling: m.kind === "text" ? null : m.request_cost_ceiling.trim() || null,
    query_cost_ceiling: m.kind === "text" ? null : m.query_cost_ceiling.trim() || null,
    context_tokenizer: m.context_tokenizer,
  };
  if (m.secret_mode === "value" && m.secret_value) {
    endpoint.secret_value = m.secret_value;
    endpoint.secret_ref = null;
  } else if (m.secret_mode === "ref" && m.secret_ref) {
    endpoint.secret_ref = m.secret_ref;
    endpoint.secret_value = null;
  } else {
    endpoint.secret_ref = null;
    endpoint.secret_value = null;
  }
  return endpoint;
}

interface ModelProbeItem {
  key: string;
  display_name: string;
  type: string;
  loaded_instances: number;
}

interface ModelConnectionTestResult {
  ok: boolean;
  probe_kind: string;
  target_url: string;
  model: string;
  latency_ms: number;
  message: string;
  error_type?: string | null;
  model_available?: boolean | null;
  model_loaded?: boolean | null;
  models: ModelProbeItem[];
}
interface VoiceAsrEnvironmentCheckResult {
  ok: boolean;
  provider: string;
  model: string;
  runs_local: boolean;
  dependency_available?: boolean | null;
  package_version?: string | null;
  model_load_checked: boolean;
  message: string;
}

interface AmapConnectionTestStep {
  name: string;
  ok: boolean;
  latency_ms: number;
  message: string;
  error_type?: string | null;
}

interface AmapConnectionTestResult {
  ok: boolean;
  steps: AmapConnectionTestStep[];
  latency_ms: number;
  message: string;
}

interface HubConfig {
  [key: string]: unknown;
  schema_version: number;
  models: Record<string, HubModel>;
  routes: Record<string, { primary: string; fallbacks?: string[]; timeout_ms?: number | null }>;
  capability_models?: {
    vision?: string | null;
    image_generation?: string | null;
    video_generation?: string | null;
  };
  voice?: HubVoiceConfig | null;
  run_budget?: { cost_currency?: string | null; max_daily_cost?: number | null; max_monthly_cost?: number | null };
  tools?: HubToolsConfig;
  observability: { log_level: string; trace_sample_rate: number; retain_days: number };
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * 配置值来自 Vue ref 时可能是响应式 Proxy，浏览器的 structuredClone
 * 无法克隆 Proxy。配置本身是 JSON 数据，递归重建即可同时去除响应式包装。
 */
function cloneConfigValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(cloneConfigValue);
  if (!isPlainRecord(value)) return value;
  return Object.fromEntries(
    Object.entries(value).map(([key, child]) => [key, cloneConfigValue(child)]),
  );
}

/**
 * 模型工作区只编辑自己认识的配置字段。保存时递归合并服务端原配置，
 * 防止 screen_awareness、主动输出等其他模块被 Pydantic 默认值覆盖。
 */
function mergePreservingUnknown(base: unknown, updates: unknown): unknown {
  if (!isPlainRecord(base) || !isPlainRecord(updates)) return cloneConfigValue(updates);
  const merged = cloneConfigValue(base) as Record<string, unknown>;
  for (const [key, value] of Object.entries(updates)) {
    merged[key] = key in base ? mergePreservingUnknown(base[key], value) : cloneConfigValue(value);
  }
  return merged;
}
interface HubToolsConfig {
  enabled: boolean;
  max_tool_rounds: number;
  query: {
    location_enabled: boolean;
    weather_enabled: boolean;
    nearby_enabled: boolean;
    route_enabled: boolean;
    default_city: string | null;
    precise_location_policy: "ask_each_time" | "allow_session";
  };
  amap: {
    admin_probe_cost: { cost_currency: string | null; request_cost_ceiling: string | null };
    enabled: boolean;
    base_url: string;
    secret_ref?: string | null;
    secret_value?: string | null;
    timeout_ms: number;
    max_retries: number;
    max_concurrency: number;
    requests_per_minute: number;
  };
  desktop_actions: {
    enabled: boolean;
    allowed_apps: string[];
    allowed_url_schemes: string[];
    allowed_url_hosts: string[];
    allow_volume: boolean;
    allow_clipboard: boolean;
  };
  browser_workflow: { enabled: boolean };
  commute: {
    enabled: boolean;
    origin: string | null;
    mode: "driving" | "transit" | "walking";
    buffer_minutes: number;
  };
  web_fetch: {
    enabled: boolean;
    timeout_ms: number;
    max_bytes: number;
    max_chars: number;
    max_redirects: number;
  };
  web_search: {
    enabled: boolean;
    provider: "auto" | "duckduckgo" | "tavily";
    tavily_api_key_env: string;
    max_results: number;
    timeout_ms: number;
  };
}
interface HubVoiceAsr {
  provider: "mimo" | "faster_whisper" | "sherpa_streaming";
  model: string;
  base_url?: string | null;
  language: "auto" | "zh" | "en";
  secret_ref?: string | null;
  secret_value?: string | null;
  device?: "auto" | "cpu" | "cuda";
  compute_type?: string;
  runs_local?: boolean;
  cost_currency?: string | null;
  request_cost_ceiling?: string | number | null;
}
interface HubVoiceTts {
  provider: "mimo" | "edge_tts" | "senseaudio";
  model: string;
  base_url?: string | null;
  voice: string;
  enabled: boolean;
  secret_ref?: string | null;
  secret_value?: string | null;
  cost_currency?: string | null;
  request_cost_ceiling?: string | number | null;
}
interface HubVoiceConfig {
  asr: HubVoiceAsr | null;
  tts: HubVoiceTts[];
}
interface DraftModel {
  context_tokenizer: HubContextTokenizer | null;
  key: string;
  enabled: boolean;
  kind: ModelKind;
  provider: string;
  model: string;
  base_url: string;
  secret_mode: "value" | "ref" | "none";
  secret_value: string;
  secret_ref: string;
  runs_local: boolean;
  max_privacy_level: string;
  supports_json_mode: boolean;
  supports_tool_calling: boolean;
  thinking_mode: "provider_default" | "enabled" | "disabled";
  timeout_ms: number;
  max_retries: number;
  max_tokens: number;
  max_context_tokens: number;
  admin_probe_cost_currency: string;
  admin_probe_request_cost_ceiling: string;
  input_cost_per_million: number | undefined;
  output_cost_per_million: number | undefined;
  cost_currency: string;
  request_cost_ceiling: string;
  query_cost_ceiling: string;
}

interface DraftRoute {
  primary: string;
  fallbacks: string[];
  timeout_ms: number | null;
}

interface DraftVoiceAsr {
  enabled: boolean;
  provider: "mimo" | "faster_whisper" | "sherpa_streaming";
  model: string;
  base_url: string;
  language: "auto" | "zh" | "en";
  device: "auto" | "cpu" | "cuda";
  compute_type: string;
  secret_mode: "value" | "ref" | "none";
  secret_value: string;
  secret_ref: string;
  cost_currency: string;
  request_cost_ceiling: string;
}

interface DraftVoiceTts {
  provider: "mimo" | "edge_tts" | "senseaudio";
  model: string;
  base_url: string;
  voice: string;
  enabled: boolean;
  secret_mode: "value" | "ref" | "none";
  secret_value: string;
  secret_ref: string;
  cost_currency: string;
  request_cost_ceiling: string;
}

interface DraftVoice {
  asr: DraftVoiceAsr;
  tts: DraftVoiceTts[];
}

interface DraftCostLimits { currency: string; daily: number | undefined; monthly: number | undefined }

interface DraftState {
  cost_limits: DraftCostLimits;
  schema_version: number;
  models: DraftModel[];
  routes: Record<string, DraftRoute>;
  capability_models: {
    vision: string;
    image_generation: string;
    video_generation: string;
  };
  voice: DraftVoice;
  tools: HubToolsConfig;
  observability: { log_level: string; trace_sample_rate: number; retain_days: number };
}

const api = inject("adminApi") as AdminApi;
const emit = defineEmits<{ status: [text: string, error?: boolean] }>();

const current = ref<{ version: number; content_hash: string; published_at: string; config: HubConfig } | null>(null);
const draftJson = ref("");
const editMode = ref<"visual" | "json">("visual");
const activeSection = ref<"basic" | "connection" | "runtime">("basic");
const busy = ref(false);
const testingConnection = ref(false);
const connectionTest = ref<ModelConnectionTestResult | null>(null);
const testingVoiceAsr = ref(false);
const voiceAsrCheck = ref<VoiceAsrEnvironmentCheckResult | null>(null);
const testingAmap = ref(false);
const amapTestResult = ref<AmapConnectionTestResult | null>(null);
const activeModelTab = ref(0);
const activeMainTab = ref("routes");
const route = useRoute();
watch(
  () => route.query.tab,
  (tab) => {
    const mapping: Record<string, string> = { services: "models", routing: "routes", tools: "tools", voice: "voice" };
    activeMainTab.value = mapping[String(tab ?? "services")] ?? "models";
  },
  { immediate: true },
);

const defaultModel = (): DraftModel => ({
  key: "",
  enabled: true,
  kind: "text",
  provider: "openai_compatible",
  model: "",
  base_url: "https://token.sensenova.cn/v1",
  secret_mode: "value",
  secret_value: "",
  secret_ref: "env:API_KEY",
  runs_local: false,
  max_privacy_level: "L1",
  supports_json_mode: false,
  supports_tool_calling: false,
  thinking_mode: "provider_default",
  timeout_ms: 12000,
  max_retries: 1,
  max_tokens: 2048,
  max_context_tokens: 131072,
  admin_probe_cost_currency: "",
  admin_probe_request_cost_ceiling: "",
  input_cost_per_million: undefined,
  output_cost_per_million: undefined,
  cost_currency: "",
  request_cost_ceiling: "",
  query_cost_ceiling: "",
  context_tokenizer: null,
});

const defaultRoute = (): DraftRoute => ({ primary: "", fallbacks: [], timeout_ms: null });
const defaultCapabilityModels = () => ({ vision: "", image_generation: "", video_generation: "" });

const defaultObservability = () => ({ log_level: "INFO", trace_sample_rate: 1.0, retain_days: 14 });

const defaultTools = (): HubToolsConfig => ({
  enabled: false,
  max_tool_rounds: 1,
  query: {
    location_enabled: true,
    weather_enabled: true,
    nearby_enabled: true,
    route_enabled: true,
    default_city: "济南市",
    precise_location_policy: "ask_each_time",
  },
  amap: {
    admin_probe_cost: { cost_currency: null, request_cost_ceiling: null },
    enabled: false,
    base_url: "https://restapi.amap.com",
    secret_ref: "env:AMAP_WEB_SERVICE_KEY",
    secret_value: null,
    timeout_ms: 3500,
    max_retries: 1,
    max_concurrency: 2,
    requests_per_minute: 30,
  },
  desktop_actions: {
    enabled: false,
    allowed_apps: [],
    allowed_url_schemes: ["http", "https"],
    allowed_url_hosts: [],
    allow_volume: false,
    allow_clipboard: false,
  },
  browser_workflow: { enabled: false },
  commute: {
    enabled: false,
    origin: null,
    mode: "driving",
    buffer_minutes: 10,
  },
  web_fetch: {
    enabled: false,
    timeout_ms: 8000,
    max_bytes: 1048576,
    max_chars: 12000,
    max_redirects: 3,
  },
  web_search: {
    enabled: false,
    provider: "auto",
    tavily_api_key_env: "",
    max_results: 5,
    timeout_ms: 8000,
  },
});

const defaultVoiceAsr = (): DraftVoiceAsr => ({
  enabled: false,
  provider: "mimo",
  model: "mimo-v2.5-asr",
  base_url: "https://api.xiaomimimo.com/v1",
  language: "auto",
  device: "auto",
  compute_type: "default",
  secret_mode: "value",
  secret_value: "",
  secret_ref: "env:MIMO_API_KEY",
  cost_currency: "",
  request_cost_ceiling: "",
});

const defaultVoiceTts = (provider: "mimo" | "edge_tts" | "senseaudio" = "mimo"): DraftVoiceTts => ({
  provider,
  model: provider === "mimo" ? "mimo-v2.5-tts" : provider === "senseaudio" ? "sensenova-tts-2.0" : "edge-tts",
  // senseaudio 默认跟随「声音管理」共享连接：base_url/密钥留空，仅指定音色。
  base_url: provider === "mimo" ? "https://api.xiaomimimo.com/v1" : "",
  voice: provider === "mimo" ? "冰糖" : provider === "senseaudio" ? "male_0018_a" : "zh-CN-XiaoxiaoNeural",
  enabled: true,
  cost_currency: "",
  request_cost_ceiling: "",
  secret_mode: provider === "senseaudio" ? "none" : "value",
  secret_value: "",
  secret_ref: provider === "senseaudio" ? "env:SENSEAUDIO_API_KEY" : "env:MIMO_API_KEY",
});

const defaultVoice = (): DraftVoice => ({ asr: defaultVoiceAsr(), tts: [] });

function onAsrProviderChange(provider: "mimo" | "faster_whisper" | "sherpa_streaming") {
  voiceAsrCheck.value = null;
  const asr = draft.value.voice.asr;
  asr.provider = provider;
  asr.cost_currency = "";
  asr.request_cost_ceiling = "";
  if (provider === "faster_whisper") {
    if (asr.model.startsWith("mimo-")) asr.model = "small";
    asr.base_url = "";
    asr.device = "auto";
    asr.compute_type = "default";
    asr.secret_mode = "none";
    asr.secret_value = "";
    return;
  }
  if (provider === "sherpa_streaming") {
    if (!asr.model || asr.model.startsWith("mimo-") || ["tiny", "base", "small", "medium", "large-v3"].includes(asr.model)) {
      asr.model = "models/sherpa-streaming-zipformer";
    }
    asr.base_url = "";
    asr.secret_mode = "none";
    asr.secret_value = "";
    return;
  }
  if (
    !asr.model
    || ["tiny", "base", "small", "medium", "large-v3"].includes(asr.model)
    || asr.model.startsWith("models/")
  ) {
    asr.model = "mimo-v2.5-asr";
  }
  asr.base_url = "https://api.xiaomimimo.com/v1";
  asr.secret_mode = asr.secret_value ? "value" : asr.secret_ref ? "ref" : "value";
}

async function checkLocalAsrEnvironment() {
  const asr = draft.value.voice.asr;
  if (asr.provider !== "faster_whisper") return;
  if (!asr.model.trim()) {
    ElMessage.warning("请先填写 faster-whisper 模型名");
    return;
  }
  testingVoiceAsr.value = true;
  voiceAsrCheck.value = null;
  const result = await withToast(
    () => api.request<VoiceAsrEnvironmentCheckResult>(
      "/api/v1/admin/config/voice/asr/check",
      {
        method: "POST",
        body: JSON.stringify({
          asr: {
            provider: "faster_whisper",
            model: asr.model,
            base_url: null,
            language: asr.language,
            device: asr.device,
            compute_type: asr.compute_type,
            runs_local: true,
            secret_ref: null,
            secret_value: null,
          },
        }),
      },
    ),
    "本地 ASR 自检失败",
  );
  testingVoiceAsr.value = false;
  if (result === null) return;
  voiceAsrCheck.value = result;
  if (result.ok) ElMessage.success(result.message);
  else ElMessage.warning(result.message);
}

function cleanRequestPrice(price: HubToolsConfig["amap"]["admin_probe_cost"]) {
  return {
    cost_currency: price?.cost_currency?.trim().toUpperCase() || null,
    request_cost_ceiling: price?.request_cost_ceiling?.trim() || null,
  };
}

async function testAmapConnection() {
  const amap = draft.value.tools.amap;
  if (!amap.enabled) {
    ElMessage.warning("请先启用高德 Provider");
    return;
  }
  if (!amap.secret_value && !amap.secret_ref) {
    ElMessage.warning("请先填写高德 Key 或 Key 环境变量");
    return;
  }
  testingAmap.value = true;
  amapTestResult.value = null;
  const result = await withToast(
    () => api.request<AmapConnectionTestResult>(
      "/api/v1/admin/config/tools/amap/test",
      {
        method: "POST",
        body: JSON.stringify({
          admin_probe_cost: cleanRequestPrice(amap.admin_probe_cost),
          base_url: amap.base_url,
          secret_ref: amap.secret_ref,
          secret_value: amap.secret_value,
          timeout_ms: amap.timeout_ms,
          max_retries: amap.max_retries,
          max_concurrency: amap.max_concurrency,
          requests_per_minute: amap.requests_per_minute,
        }),
      },
    ),
    "高德连接测试失败",
  );
  testingAmap.value = false;
  if (result === null) return;
  amapTestResult.value = result;
  if (result.ok) {
    ElMessage.success(result.message);
  } else {
    ElMessage.error(`高德连接测试失败：${result.message}`);
  }
}

/** 旧配置可能缺少后续版本新增的 tools 子键，合并默认值保证模板绑定安全。 */
function normalizeTools(tools: HubToolsConfig | undefined | null): HubToolsConfig {
  const base = defaultTools();
  if (!tools) return base;
  return {
    ...base,
    ...tools,
    query: { ...base.query, ...tools.query },
    amap: { ...base.amap, ...tools.amap, admin_probe_cost: tools.amap?.admin_probe_cost ?? base.amap.admin_probe_cost },
    desktop_actions: { ...base.desktop_actions, ...tools.desktop_actions },
    browser_workflow: { ...base.browser_workflow, ...tools.browser_workflow },
    commute: { ...base.commute, ...tools.commute },
    web_fetch: { ...base.web_fetch, ...tools.web_fetch },
    web_search: { ...base.web_search, ...tools.web_search },
  };
}

const draft = ref<DraftState>({
  cost_limits: { currency: "", daily: undefined, monthly: undefined },
  schema_version: 1,
  models: [],
  routes: { dialogue: defaultRoute(), utility: defaultRoute(), private: defaultRoute() },
  capability_models: defaultCapabilityModels(),
  voice: defaultVoice(),
  tools: defaultTools(),
  observability: defaultObservability(),
});

function hubConfigToDraft(config: HubConfig | undefined | null): DraftState {
  if (!config) {
    return {
      cost_limits: { currency: "", daily: undefined, monthly: undefined },
      schema_version: 1,
      models: [],
      routes: { dialogue: defaultRoute(), utility: defaultRoute(), private: defaultRoute() },
      capability_models: defaultCapabilityModels(),
      voice: defaultVoice(),
      tools: defaultTools(),
      observability: defaultObservability(),
    };
  }
  const models: DraftModel[] = Object.entries(config.models).map(([key, m]) => {
    let secretMode: "value" | "ref" | "none" = "none";
    if (m.secret_value) secretMode = "value";
    else if (m.secret_ref) secretMode = "ref";
    return {
      key,
      enabled: m.enabled ?? true,
      kind: m.kind ?? "text",
      provider: m.provider ?? "openai_compatible",
      model: m.model ?? "",
      base_url: m.base_url ?? "",
      secret_mode: secretMode,
      secret_value: m.secret_value ?? "",
      secret_ref: m.secret_ref ?? "",
      runs_local: m.runs_local ?? false,
      max_privacy_level: m.max_privacy_level ?? "L1",
      supports_json_mode: m.supports_json_mode ?? false,
      supports_tool_calling: m.supports_tool_calling ?? false,
      thinking_mode: m.thinking_mode ?? "provider_default",
      timeout_ms: m.timeout_ms ?? 12000,
      max_retries: m.max_retries ?? 1,
      max_tokens: m.max_tokens ?? 2048,
      max_context_tokens: m.max_context_tokens ?? 131072,
      admin_probe_cost_currency: m.admin_probe_cost_currency ?? "",
      admin_probe_request_cost_ceiling: m.admin_probe_request_cost_ceiling == null ? "" : String(m.admin_probe_request_cost_ceiling),
      input_cost_per_million: m.input_cost_per_million ?? undefined,
      output_cost_per_million: m.output_cost_per_million ?? undefined,
      cost_currency: m.cost_currency ?? "",
      request_cost_ceiling: m.request_cost_ceiling == null ? "" : String(m.request_cost_ceiling),
      query_cost_ceiling: m.query_cost_ceiling == null ? "" : String(m.query_cost_ceiling),
      context_tokenizer: m.context_tokenizer ? { ...m.context_tokenizer } : null,
    };
  });
  const routes: Record<string, DraftRoute> = {};
  for (const [name, r] of Object.entries(config.routes ?? {})) {
    routes[name] = {
      primary: r.primary ?? "",
      fallbacks: r.fallbacks ?? [],
      timeout_ms: r.timeout_ms ?? null,
    };
  }
  const asr = config.voice?.asr;
  const asrSecretMode = asr?.secret_value ? "value" : asr?.secret_ref ? "ref" : "none";
  const asrDefaultModel =
    asr?.provider === "faster_whisper"
      ? "small"
      : asr?.provider === "sherpa_streaming"
        ? "models/sherpa-streaming-zipformer"
        : "mimo-v2.5-asr";
  const draftAsr: DraftVoiceAsr = asr
    ? {
        enabled: true,
        provider: asr.provider ?? "mimo",
        cost_currency: asr.cost_currency ?? "",
        request_cost_ceiling: asr.request_cost_ceiling == null ? "" : String(asr.request_cost_ceiling),
        model: asr.model ?? asrDefaultModel,
        base_url: asr.provider === "sherpa_streaming" ? "" : asr.base_url ?? "",
        language: asr.language ?? "auto",
        device: asr.device ?? "auto",
        compute_type: asr.compute_type ?? "default",
        secret_mode: asrSecretMode,
        secret_value: asr.secret_value ?? "",
        secret_ref: asr.secret_ref ?? "env:MIMO_API_KEY",
      }
    : defaultVoiceAsr();
  const draftTts: DraftVoiceTts[] = (config.voice?.tts ?? []).map((p) => {
    // 归一化：早期保存的 senseaudio 条目可能还带着 edge-tts 的模型/音色，
    // 加载时重置为 senseaudio 默认，避免拿 edge 音色去调 SenseAudio。
    const staleSenseaudio =
      p.provider === "senseaudio"
      && (p.model === "edge-tts" || (p.voice ?? "").startsWith("zh-CN-"));
    const fresh = staleSenseaudio ? defaultVoiceTts("senseaudio") : null;
    return {
      provider: p.provider,
      cost_currency: p.cost_currency ?? "",
      request_cost_ceiling: p.request_cost_ceiling == null ? "" : String(p.request_cost_ceiling),
      model: fresh?.model ?? p.model ?? (p.provider === "mimo" ? "mimo-v2.5-tts" : "edge-tts"),
      base_url: p.base_url ?? "",
      voice: fresh?.voice ?? p.voice ?? (p.provider === "mimo" ? "冰糖" : "zh-CN-XiaoxiaoNeural"),
      enabled: p.enabled ?? true,
      secret_mode: p.secret_value ? "value" : p.secret_ref ? "ref" : "none",
      secret_value: p.secret_value ?? "",
      secret_ref: p.secret_ref ?? "env:MIMO_API_KEY",
    };
  });
  return {
    cost_limits: { currency: config.run_budget?.cost_currency ?? "",
      daily: config.run_budget?.max_daily_cost ?? undefined,
      monthly: config.run_budget?.max_monthly_cost ?? undefined },
    schema_version: config.schema_version ?? 1,
    models,
    routes,
    capability_models: {
      vision: config.capability_models?.vision ?? "",
      image_generation: config.capability_models?.image_generation ?? "",
      video_generation: config.capability_models?.video_generation ?? "",
    },
    voice: { asr: draftAsr, tts: draftTts },
    tools: normalizeTools(config.tools),
    observability: config.observability ?? defaultObservability(),
  };
}

function draftToHubConfig(d: DraftState): HubConfig {
  const models: Record<string, HubModel> = {};
  for (const m of d.models) {
    const endpoint: HubModel = {
      enabled: m.enabled,
      kind: m.kind,
      provider: m.provider,
      model: m.model,
      base_url: m.base_url,
      runs_local: m.runs_local,
      max_privacy_level: m.max_privacy_level,
      supports_json_mode: m.supports_json_mode,
      supports_tool_calling: m.supports_tool_calling,
      thinking_mode: m.thinking_mode,
      timeout_ms: m.timeout_ms,
      max_retries: m.max_retries,
      max_tokens: m.max_tokens ?? null,
      max_context_tokens: m.max_context_tokens,
      admin_probe_cost_currency: m.admin_probe_cost_currency.trim().toUpperCase() || null,
    admin_probe_request_cost_ceiling: m.admin_probe_request_cost_ceiling.trim() || null,
    input_cost_per_million: m.input_cost_per_million ?? null,
      output_cost_per_million: m.output_cost_per_million ?? null,
      cost_currency: m.cost_currency.trim().toUpperCase() || null,
    request_cost_ceiling: m.kind === "text" ? null : m.request_cost_ceiling.trim() || null,
    query_cost_ceiling: m.kind === "text" ? null : m.query_cost_ceiling.trim() || null,
    context_tokenizer: m.context_tokenizer,
    };
    if (m.secret_mode === "value" && m.secret_value) {
      endpoint.secret_value = m.secret_value;
      endpoint.secret_ref = null;
    } else if (m.secret_mode === "ref" && m.secret_ref) {
      endpoint.secret_ref = m.secret_ref;
      endpoint.secret_value = null;
    } else {
      endpoint.secret_ref = null;
      endpoint.secret_value = null;
    }
    models[m.key] = endpoint;
  }
  const routes: Record<string, { primary: string; fallbacks: string[]; timeout_ms: number | null }> = {};
  for (const [name, r] of Object.entries(d.routes)) {
    routes[name] = { primary: r.primary, fallbacks: r.fallbacks, timeout_ms: r.timeout_ms };
  }
  const voiceAsr: HubVoiceAsr | null = d.voice.asr.enabled
    ? d.voice.asr.provider === "faster_whisper"
      ? {
          provider: "faster_whisper",
          model: d.voice.asr.model,
          base_url: null,
          language: d.voice.asr.language,
          device: d.voice.asr.device,
          compute_type: d.voice.asr.compute_type,
          runs_local: true,
          secret_ref: null,
          secret_value: null,
        }
    : d.voice.asr.provider === "sherpa_streaming"
      ? {
          provider: "sherpa_streaming",
          model: d.voice.asr.model,
          base_url: null,
          language: "auto",
          device: "cpu",
          compute_type: "default",
          runs_local: true,
          secret_ref: null,
          secret_value: null,
        }
      : {
          provider: "mimo",
          model: d.voice.asr.model,
          base_url: d.voice.asr.base_url,
          language: d.voice.asr.language,
          device: "auto",
          compute_type: "default",
          runs_local: false,
          ...(assembleSecret(d.voice.asr)),
        }
    : null;
  if (voiceAsr) {
    voiceAsr.cost_currency = d.voice.asr.cost_currency.trim().toUpperCase() || null;
    voiceAsr.request_cost_ceiling = d.voice.asr.request_cost_ceiling.trim() || null;
  }
  const voiceTts: HubVoiceTts[] = d.voice.tts.map((p) => ({
    provider: p.provider,
    model: p.model,
    base_url: p.provider !== "edge_tts" ? p.base_url || null : null,
    voice: p.voice,
    enabled: p.enabled,
    cost_currency: p.cost_currency.trim().toUpperCase() || null,
    request_cost_ceiling: p.request_cost_ceiling.trim() || null,
    ...(p.provider !== "edge_tts" ? assembleSecret(p) : { secret_ref: null, secret_value: null }),
  }));
  return {
    schema_version: d.schema_version,
    models,
    routes,
    capability_models: {
      vision: d.capability_models.vision || null,
      image_generation: d.capability_models.image_generation || null,
      video_generation: d.capability_models.video_generation || null,
    },
    voice: { asr: voiceAsr, tts: voiceTts },
    run_budget: { cost_currency: d.cost_limits.currency.trim().toUpperCase() || null,
      max_daily_cost: d.cost_limits.daily ?? null, max_monthly_cost: d.cost_limits.monthly ?? null },
    tools: { ...d.tools, amap: { ...d.tools.amap, admin_probe_cost: cleanRequestPrice(d.tools.amap.admin_probe_cost) } },
    observability: d.observability,
  };
}

interface SecretCarrier {
  secret_mode: "value" | "ref" | "none";
  secret_value?: string | null;
  secret_ref?: string | null;
}

function assembleSecret(carrier: SecretCarrier): { secret_ref: string | null; secret_value: string | null } {
  if (carrier.secret_mode === "value" && carrier.secret_value) {
    return { secret_value: carrier.secret_value, secret_ref: null };
  }
  if (carrier.secret_mode === "ref" && carrier.secret_ref) {
    return { secret_ref: carrier.secret_ref, secret_value: null };
  }
  return { secret_ref: null, secret_value: null };
}

const enabledTextModelNames = computed(() => draft.value.models.filter((m) => m.enabled && m.kind === "text").map((m) => m.key));
const localTextModelNames = computed(() => draft.value.models.filter((m) => m.enabled && m.kind === "text" && m.runs_local).map((m) => m.key));
const visionModelNames = computed(() => draft.value.models.filter((m) => m.enabled && m.kind === "vision").map((m) => m.key));
const imageModelNames = computed(() => draft.value.models.filter((m) => m.enabled && m.kind === "image_generation").map((m) => m.key));
const videoModelNames = computed(() => draft.value.models.filter((m) => m.enabled && m.kind === "video_generation").map((m) => m.key));

const modelKindLabels: Record<ModelKind, string> = {
  text: "文本",
  vision: "视觉理解",
  image_generation: "图片生成",
  video_generation: "视频生成",
};
const modelKindOptions: Array<{ value: ModelKind; label: string }> = (
  Object.entries(modelKindLabels) as Array<[ModelKind, string]>
).map(([value, label]) => ({ value, label }));

function modelUsageLabels(modelKey: string): string[] {
  const labels: string[] = [];
  const routeLabels: Record<string, string> = {
    dialogue: "对话",
    utility: "工具",
    private: "私密",
  };
  for (const [routeName, policy] of Object.entries(draft.value.routes)) {
    const label = routeLabels[routeName] ?? routeName;
    if (policy.primary === modelKey) labels.push(`${label}主模型`);
    if (policy.fallbacks.includes(modelKey)) labels.push(`${label}备用`);
  }
  if (draft.value.capability_models.vision === modelKey) labels.push("视觉能力");
  if (draft.value.capability_models.image_generation === modelKey) labels.push("生图能力");
  if (draft.value.capability_models.video_generation === modelKey) labels.push("视频能力");
  return labels.length ? labels : ["未参与路由"];
}
const enabledModelCount = computed(() => draft.value.models.filter((m) => m.enabled).length);
const configuredRouteCount = computed(() => Object.values(draft.value.routes).filter((r) => r.primary).length);
const localModelCount = computed(() => draft.value.models.filter((m) => m.enabled && m.runs_local).length);

function addModel() {
  const m = defaultModel();
  m.key = `new_model_${draft.value.models.length + 1}`;
  draft.value.models.push(m);
  activeModelTab.value = draft.value.models.length - 1;
}

function removeModel(index: number) {
  draft.value.models.splice(index, 1);
  if (activeModelTab.value >= draft.value.models.length) {
    activeModelTab.value = Math.max(0, draft.value.models.length - 1);
  }
}

function syncDraftJson() {
  draftJson.value = JSON.stringify(draftToHubConfig(draft.value), null, 2);
}

function syncFromDraftJson() {
  try {
    const parsed = JSON.parse(draftJson.value) as HubConfig;
    draft.value = hubConfigToDraft(parsed);
  } catch {
    // ignore parse error while typing
  }
}

function discardChanges() {
  draft.value = hubConfigToDraft(current.value?.config);
  syncDraftJson();
}
const { dirty, markSaved, confirmDiscard } = useDraftGuard(
  () => JSON.stringify({ draft: draft.value, json: draftJson.value }),
  discardChanges,
  to => to.path === "/admin/models" && ["services", "routing", "tools", "voice"].includes(String(to.query.tab ?? "services")),
);
async function resetChanges() { await confirmDiscard(false); }
const loadError = ref("");
const loadingConfig = ref(false);
async function load() {
  loadingConfig.value = true;
  loadError.value = "";
  const config = await withToastStatus(
    () => api.request<typeof current.value>("/api/v1/admin/config/current"),
    (message) => { loadError.value = message; },
    "加载失败",
  );
  loadingConfig.value = false;
  if (config === null) return;
  current.value = config;
  draft.value = hubConfigToDraft(config?.config);
  syncDraftJson();
  markSaved();
}

const TOKEN_PATTERN = /^[a-z][a-z0-9_-]*(\.[a-z0-9_-]+)*$/;
const SECRET_REF_PATTERN = /^env:[A-Z][A-Z0-9_]{2,127}$/;

/**
 * 保存前的本地预校验，规则与后端 HubConfig 校验对齐，
 * 返回中文错误提示；通过则返回 null，交由后端做最终裁决。
 */
function validateCandidate(config: HubConfig): string | null {
  const models = config.models ?? {};
  const entries = Object.entries(models);
  if (!entries.length) return "至少需要保留一个模型";
  for (const [key, m] of entries) {
    if (!TOKEN_PATTERN.test(key)) {
      return `配置名称「${key || "未命名"}」不合法：需以小写字母开头，仅可用小写字母、数字、下划线和中划线`;
    }
    if (!m.model?.trim()) return `模型「${key}」未填写模型名`;
    if (!/^https?:\/\//.test((m.base_url ?? "").trim())) {
      return `模型「${key}」的 Base URL 需以 http:// 或 https:// 开头`;
    }
    if (m.secret_ref && !SECRET_REF_PATTERN.test(m.secret_ref)) {
      return `模型「${key}」的环境变量引用格式应为 env:大写环境变量名，如 env:SENSENOVA_API_KEY`;
    }
    if (typeof m.timeout_ms === "number" && (m.timeout_ms < 100 || m.timeout_ms > 120000)) {
      return `模型「${key}」的超时需在 100–120000 ms 之间`;
    }
    if (typeof m.max_retries === "number" && m.max_retries > 3) {
      return `模型「${key}」的重试次数不能超过 3`;
    }
    if (typeof m.max_tokens === "number" && (m.max_tokens < 1 || m.max_tokens > 131072)) {
      return `模型「${key}」的 max_tokens 需在 1–131072 之间`;
    }
    if (typeof m.max_context_tokens === "number" && m.max_context_tokens < 1) {
      return `模型「${key}」的上下文 tokens 需大于 0`;
    }
  }
  const routeLabels: Record<string, string> = { dialogue: "对话", utility: "工具", private: "私密" };
  const routes = config.routes ?? {};
  for (const name of ["dialogue", "utility", "private"]) {
    const route = routes[name];
    const label = routeLabels[name] ?? name;
    if (!route?.primary) return `路由「${label}」未选择首选模型`;
    if (typeof route.timeout_ms === "number" && (route.timeout_ms < 100 || route.timeout_ms > 120000)) {
      return `路由「${label}」的超时需在 100–120000 ms 之间`;
    }
    for (const endpointName of [route.primary, ...(route.fallbacks ?? [])]) {
      const endpoint = models[endpointName];
      if (!endpoint) return `路由「${label}」引用了不存在的模型：${endpointName}`;
      if (endpoint.enabled === false) return `路由「${label}」引用了已停用的模型：${endpointName}`;
      if ((endpoint.kind ?? "text") !== "text") return `路由「${label}」只能选择文本类型的模型：${endpointName}`;
      if (name === "private" && !endpoint.runs_local) return `私密路由只能选择本地运行的模型：${endpointName}`;
    }
  }
  const capabilityFields: Array<["vision" | "image_generation" | "video_generation", ModelKind, string]> = [
    ["vision", "vision", "视觉理解"],
    ["image_generation", "image_generation", "图片生成"],
    ["video_generation", "video_generation", "视频生成"],
  ];
  const capability = config.capability_models ?? {};
  for (const [field, kind, label] of capabilityFields) {
    const name = capability[field];
    if (!name) continue;
    const endpoint = models[name];
    if (!endpoint) return `${label}能力引用了不存在的模型：${name}`;
    if (endpoint.enabled === false) return `${label}能力引用了已停用的模型：${name}`;
    if ((endpoint.kind ?? "text") !== kind) return `${label}能力需要选择「${modelKindLabels[kind]}」类型的模型：${name}`;
  }
  const voice = config.voice ?? { asr: null, tts: [] };
  if (voice.asr) {
    if (!voice.asr.model?.trim()) return "语音识别未填写模型名";
    if (voice.asr.provider === "mimo") {
      if (!/^https?:\/\//.test((voice.asr.base_url ?? "").trim())) {
        return "MiMo 语音识别的 Base URL 需以 http:// 或 https:// 开头";
      }
      if (!voice.asr.secret_value && !voice.asr.secret_ref) {
        return "MiMo 语音识别需要配置 API Key（直接填写或使用环境变量引用）";
      }
      if (voice.asr.secret_ref && !SECRET_REF_PATTERN.test(voice.asr.secret_ref)) {
        return "语音识别的环境变量引用格式应为 env:大写环境变量名，如 env:MIMO_API_KEY";
      }
    } else if (!voice.asr.compute_type?.trim()) {
      return "faster-whisper 需要填写 compute type";
    }
  }
  if (voice.tts.length > 4) return "语音合成链最多 4 个提供方";
  for (const [index, p] of voice.tts.entries()) {
    if (!p.voice?.trim()) return `语音合成第 ${index + 1} 项未填写音色`;
    if (p.provider === "mimo") {
      if (!/^https?:\/\//.test((p.base_url ?? "").trim())) {
        return `语音合成第 ${index + 1} 项（MiMo）的 Base URL 需以 http:// 或 https:// 开头`;
      }
      if (!p.secret_value && !p.secret_ref) {
        return `语音合成第 ${index + 1} 项（MiMo）需要配置 API Key`;
      }
    }
  }
  const tools = config.tools;
  if (tools?.enabled) {
    if (!tools.amap.enabled) return "启用地图与天气工具时必须启用高德 Provider";
    if (!tools.amap.secret_value && !tools.amap.secret_ref) {
      return "启用地图与天气工具时必须配置高德 Web 服务 Key";
    }
    if (tools.amap.secret_ref && !SECRET_REF_PATTERN.test(tools.amap.secret_ref)) {
      return "高德 Key 环境变量引用格式应为 env:AMAP_WEB_SERVICE_KEY";
    }
    if (!Object.values(models).some((model) => model.enabled && model.supports_tool_calling)) {
      return "至少需要一个启用的文本模型声明支持 Function Calling";
    }
  }
  if (config.tools?.commute.enabled && !(config.tools.commute.origin ?? "").trim()) {
    return "启用出行管家时必须填写出发点地址";
  }
  return null;
}

function addVoiceTts(provider: "mimo" | "edge_tts" | "senseaudio") {
  if (draft.value.voice.tts.length >= 4) {
    ElMessage.warning("语音合成链最多 4 个提供方");
    return;
  }
  draft.value.voice.tts.push(defaultVoiceTts(provider));
}

function moveVoiceTts(index: number, offset: number) {
  const list = draft.value.voice.tts;
  const target = index + offset;
  if (target < 0 || target >= list.length) return;
  [list[index], list[target]] = [list[target], list[index]];
}

function removeVoiceTts(index: number) {
  draft.value.voice.tts.splice(index, 1);
}

function onTtsProviderChange(p: DraftVoiceTts) {
  p.cost_currency = "";
  p.request_cost_ceiling = "";
  const fresh = defaultVoiceTts(p.provider);
  p.model = fresh.model;
  p.base_url = fresh.base_url;
  p.voice = fresh.voice;
  p.secret_mode = fresh.secret_mode;
}

const mimoVoiceOptions = ["冰糖", "茉莉", "苏打", "白桦", "Mia", "Chloe", "Milo", "Dean"];
const edgeVoiceOptions = [
  "zh-CN-XiaoxiaoNeural",
  "zh-CN-YunxiNeural",
  "zh-CN-YunyangNeural",
  "zh-CN-XiaoyiNeural",
];
// Free 套餐可合成的系统音色（静态兜底）；克隆/生成音色从「声音管理」目录动态加载。
const senseaudioFreeVoiceOptions = [
  { label: "沙哑青年 male_0018_a（Free）", value: "male_0018_a" },
  { label: "儒雅道长 male_0004_a（Free）", value: "male_0004_a" },
  { label: "可爱萌娃 child_0001_a（Free）", value: "child_0001_a" },
  { label: "可爱萌娃 child_0001_b（Free）", value: "child_0001_b" },
];

interface SenseaudioCatalogVoice {
  category: string;
  voice_id: string;
  voice_name: string;
  free_tier?: boolean;
}

const senseaudioCatalogVoices = ref<SenseaudioCatalogVoice[]>([]);

async function loadSenseaudioVoices() {
  try {
    const result = await api.request<{ voices: SenseaudioCatalogVoice[] }>(
      "/api/v1/admin/senseaudio/voices?voice_type=all",
    );
    senseaudioCatalogVoices.value = result.voices;
  } catch {
    // SenseAudio 未启用或目录不可用：保留静态 Free 选项
  }
}

const senseaudioVoiceOptions = computed(() => {
  // 只列出本账号能合成的：克隆/生成音色 + Free 档系统音色；其余系统音色选了也会被上游拒绝。
  const usable = senseaudioCatalogVoices.value.filter(
    (v) => v.category !== "system" || v.free_tier,
  );
  const seen = new Set(senseaudioFreeVoiceOptions.map((v) => v.value));
  const dynamic = usable.map((v) => ({
    value: v.voice_id,
    label:
      `${v.voice_name} ${v.voice_id}` +
      `（${v.category === "voice_clone" ? "克隆" : v.category === "voice_generation" ? "生成" : "Free"}）`,
  }));
  return [...senseaudioFreeVoiceOptions, ...dynamic.filter((v) => !seen.has(v.value))];
});

async function saveConfig() {
  busy.value = true;
  let edited: HubConfig;
  try {
    if (editMode.value === "visual") {
      syncDraftJson();
    }
    edited = JSON.parse(draftJson.value) as HubConfig;
  } catch (error) {
    const message = error instanceof Error ? error.message : "保存失败";
    emit("status", message, true);
    ElMessage.error(message);
    busy.value = false;
    return;
  }
  const candidate = mergePreservingUnknown(current.value?.config ?? {}, edited) as HubConfig;
  const problem = validateCandidate(candidate);
  if (problem) {
    emit("status", problem, true);
    ElMessage.error(problem);
    busy.value = false;
    return;
  }
  const saved = await withToastStatus(
    () => api.request<typeof current.value>("/api/v1/admin/config/current", {
      method: "PUT",
      body: JSON.stringify(candidate),
    }),
    (message) => emit("status", message, true),
    "保存失败",
  );
  busy.value = false;
  if (saved === null) return;
  current.value = saved;
  draft.value = hubConfigToDraft(saved?.config);
  syncDraftJson();
  markSaved();
  const message = "配置已保存并生效";
  emit("status", message);
  ElMessage.success(message);
}

onMounted(load);
// 每次进入模型模块时刷新 SenseAudio 音色目录（新克隆的音色会出现在语音服务下拉里）
onActivated(() => {
  void loadSenseaudioVoices();
});
</script>

<template>
  <section class="models-page admin-page" v-loading="loadingConfig">
    <PageHeader>
      <template v-if="current" #actions>
      <div class="tabs-actions">
        <div class="tab-meta"><span>配置哈希</span><code>{{ current.content_hash.slice(0, 12) }}</code></div>
        <div class="tab-meta"><span>状态</span><strong class="live-status">{{ dirty ? "有未保存修改" : "已生效" }}</strong></div>
        <el-button plain @click="syncDraftJson(); editMode = editMode === 'json' ? 'visual' : 'json'">{{ editMode === 'json' ? '返回可视化' : '配置 JSON' }}</el-button>
        <el-button :disabled="!dirty || busy" @click="resetChanges">放弃修改</el-button>
        <el-button type="primary" :loading="busy" :disabled="!dirty" @click="saveConfig">保存全部配置并生效</el-button>
      </div>
      </template>
    </PageHeader>
    <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" show-icon><el-button @click="load">重试</el-button></el-alert>
    <template v-if="current">

    <div class="summary-grid">
      <article><span class="summary-icon">▱</span><div><small>启用模型</small><strong>{{ enabledModelCount }} 个</strong></div><b>运行中</b></article>
      <article><span class="summary-icon">⌁</span><div><small>路由策略</small><strong>{{ configuredRouteCount }} 条</strong></div></article>
      <article><span class="summary-icon">⌂</span><div><small>本地模型</small><strong>{{ localModelCount }} 个</strong></div></article>
      <article><span class="summary-icon">◎</span><div><small>日志等级</small><strong>{{ draft.observability.log_level }}</strong></div></article>
    </div>

    <div v-if="editMode === 'json'" class="global-card json-card">
      <div class="global-head">
        <div><h2>完整配置 JSON</h2><p>这里编辑的是模型、路由和日志在内的整份配置。</p></div>
        <el-tag type="warning" effect="plain">高级模式</el-tag>
      </div>
      <div class="json-editor"><el-input v-model="draftJson" type="textarea" :rows="20" resize="vertical" spellcheck="false" @input="syncFromDraftJson" /></div>
    </div>

    <div v-else class="tabs-with-actions">
      <el-tabs v-model="activeMainTab" class="main-tabs main-tabs--navigation-hidden">
        <el-tab-pane label="路由与能力" name="routes" class="scroll-pane">
        <div class="global-card">
          <div class="global-head"><div><h2>全局路由策略</h2><p>作用于整个 Hub，不属于某一个模型。决定不同任务优先调用哪个模型以及失败后的备用链。</p></div><el-tag effect="plain">全局配置</el-tag></div>
          <div class="route-list">
            <div v-for="routeName in ['dialogue', 'utility', 'private']" :key="routeName" class="route-card">
              <div class="route-name"><strong>{{ routeName === 'dialogue' ? '对话' : routeName === 'utility' ? '工具' : '私密' }}</strong><span>{{ routeName }}</span></div>
              <label class="field"><span>首选模型</span><el-select v-model="draft.routes[routeName].primary" placeholder="请选择"><el-option v-for="name in routeName === 'private' ? localTextModelNames : enabledTextModelNames" :key="name" :label="name" :value="name" /></el-select></label>
              <label class="field"><span>备用模型</span><el-select v-model="draft.routes[routeName].fallbacks" multiple collapse-tags collapse-tags-tooltip placeholder="选择备用模型"><el-option v-for="name in routeName === 'private' ? localTextModelNames : enabledTextModelNames" :key="name" :label="name" :value="name" :disabled="name === draft.routes[routeName].primary" /></el-select></label>
              <label class="field"><span>路由超时（ms）</span><el-input-number v-model="draft.routes[routeName].timeout_ms" :min="100" :max="120000" controls-position="right" placeholder="模型默认" /></label>
            </div>
          </div>
        </div>

        <div class="global-card compact-global">
          <div class="global-head">
            <div><h2>多模态与生成能力</h2><p>这些能力与文本对话路由分开选择，避免视觉或生成模型被误用为聊天模型。</p></div>
            <el-tag effect="plain">能力模型</el-tag>
          </div>
          <div class="form-grid three global-fields">
            <label class="field"><span>视觉理解</span><el-select v-model="draft.capability_models.vision" clearable placeholder="请选择视觉模型"><el-option v-for="name in visionModelNames" :key="name" :label="name" :value="name" /></el-select></label>
            <label class="field"><span>图片生成</span><el-select v-model="draft.capability_models.image_generation" clearable placeholder="请选择生图模型"><el-option v-for="name in imageModelNames" :key="name" :label="name" :value="name" /></el-select></label>
            <label class="field"><span>视频生成</span><el-select v-model="draft.capability_models.video_generation" clearable placeholder="请选择视频模型"><el-option v-for="name in videoModelNames" :key="name" :label="name" :value="name" /></el-select></label>
          </div>
          <div class="capability-hint">
            推荐免费组合：GLM-4.6V-Flash 负责视觉理解，CogView-3-Flash 负责生图，CogVideoX-Flash 负责视频生成。
          </div>
        </div>

        <div class="global-card compact-global">
          <div class="global-head"><div><h2>日志与可观测性</h2><p>全局日志策略，对所有模型和路由生效。</p></div><el-tag effect="plain">全局配置</el-tag></div>
          <div class="form-grid three global-fields">
            <label class="field"><span>日志等级</span><el-select v-model="draft.observability.log_level"><el-option v-for="level in ['DEBUG','INFO','WARNING','ERROR']" :key="level" :label="level" :value="level" /></el-select></label>
            <label class="field"><span>Trace 采样率</span><el-input-number v-model="draft.observability.trace_sample_rate" :min="0" :max="1" :step="0.1" controls-position="right" /></label>
            <label class="field"><span>保留天数</span><el-input-number v-model="draft.observability.retain_days" :min="1" :max="365" controls-position="right" /></label>
          </div>
        </div>
      </el-tab-pane>

      <el-tab-pane label="工具服务" name="tools" class="scroll-pane">
        <div class="global-card">
          <div class="global-head">
            <div><h2>查询工具</h2><p>服务端调用高德 Web 服务，Key 不会下发到聊天前端。</p></div>
            <el-switch v-model="draft.tools.enabled" active-text="启用" />
          </div>
          <div class="option-row">
            <el-checkbox v-model="draft.tools.query.location_enabled">当前位置</el-checkbox>
            <el-checkbox v-model="draft.tools.query.weather_enabled">天气</el-checkbox>
            <el-checkbox v-model="draft.tools.query.nearby_enabled">附近地点</el-checkbox>
            <el-checkbox v-model="draft.tools.query.route_enabled">路线规划</el-checkbox>
          </div>
          <div class="form-grid three global-fields">
            <label class="field"><span>工具调用轮数</span>
              <el-select v-model.number="draft.tools.max_tool_rounds">
                <el-option :value="1" label="1 轮（单次调用）" />
                <el-option :value="2" label="2 轮" />
                <el-option :value="3" label="3 轮" />
                <el-option :value="4" label="4 轮" />
              </el-select>
            </label>
          </div>
          <div class="form-grid three global-fields">
            <label class="field"><span>默认城市</span><el-input v-model="draft.tools.query.default_city" placeholder="济南市" /></label>
            <label class="field"><span>精确位置策略</span><el-select v-model="draft.tools.query.precise_location_policy"><el-option label="每次询问" value="ask_each_time" /><el-option label="会话内允许" value="allow_session" /></el-select></label>
            <label class="field"><span>高德 Provider</span><el-switch v-model="draft.tools.amap.enabled" /></label>
          </div>
          <div class="form-grid three global-fields">
            <label class="field"><span>高德 Base URL</span><el-input v-model="draft.tools.amap.base_url" disabled /></label>
            <label class="field"><span>Key 环境变量</span><el-input v-model="draft.tools.amap.secret_ref" placeholder="env:AMAP_WEB_SERVICE_KEY" /></label>
            <label class="field"><span>或直接填写 Key</span><el-input v-model="draft.tools.amap.secret_value" type="password" show-password /></label>
            <label class="field"><span>超时（ms）</span><el-input-number v-model="draft.tools.amap.timeout_ms" :min="500" :max="30000" /></label>
            <label class="field"><span>全局并发</span><el-input-number v-model="draft.tools.amap.max_concurrency" :min="1" :max="16" /></label>
            <label class="field"><span>每分钟请求上限</span><el-input-number v-model="draft.tools.amap.requests_per_minute" :min="1" :max="10000" /></label>
          </div>
          <div class="form-grid three global-fields">
            <label class="field"><span>连接自检报价币种</span><el-input v-model="draft.tools.amap.admin_probe_cost.cost_currency" maxlength="3" placeholder="CNY" /></label>
            <label class="field"><span>完整自检费用上限</span><el-input v-model="draft.tools.amap.admin_probe_cost.request_cost_ceiling" inputmode="decimal" placeholder="例如 0 或 0.002" /></label>
          </div>
          <div class="capability-hint">金额预算启用时需配置完整自检报价；包含地理编码、天气两次请求，免费请明确填 0。费用未知时保留完整上限，失败不会自动重试。</div>
          <div class="capability-hint">启用前还需在"模型列表"勾选至少一个文本模型的"支持 Function Calling"。精确位置不会写入长期记忆或日志。</div>
          <div class="form-actions mt-16">
            <el-button
              type="primary"
              :loading="testingAmap"
              :disabled="!draft.tools.amap.enabled"
              @click="testAmapConnection"
            >
              测试高德连接
            </el-button>
          </div>
          <div v-if="amapTestResult" class="test-result mt-12">
            <div :class="['test-status', amapTestResult.ok ? 'success' : 'error']">
              <span class="status-dot" :class="amapTestResult.ok ? 'ok' : 'fail'" />
              <span>{{ amapTestResult.message }}</span>
              <span class="latency">{{ amapTestResult.latency_ms.toFixed(0) }}ms</span>
            </div>
            <DataTable :data="amapTestResult.steps" size="small" class="mt-8">
              <el-table-column prop="name" label="检查项" width="120">
                <template #default="{ row }">
                  <span :class="row.ok ? 'step-ok' : 'step-fail'">
                    <span class="status-dot" :class="row.ok ? 'ok' : 'fail'" />
                    {{ row.name === 'key_resolve' ? 'Key 解析' : row.name === 'geocode' ? '地理编码' : row.name === 'weather' ? '天气接口' : row.name }}
                  </span>
                </template>
              </el-table-column>
              <el-table-column prop="message" label="结果" />
              <el-table-column prop="latency_ms" label="耗时" width="100">
                <template #default="{ row }">{{ row.latency_ms.toFixed(0) }}ms</template>
              </el-table-column>
            </DataTable>
          </div>
        </div>

        <div class="global-card mt-16">
          <div class="global-head">
            <div>
              <h2>桌面动作白名单（PC-01）</h2>
              <p>只放行显式列出的应用与 URL 主机，精确匹配、大小写不敏感；不挂载为聊天工具，仅经行动计划触发。默认完全关闭。</p>
            </div>
            <el-switch v-model="draft.tools.desktop_actions.enabled" active-text="启用" />
          </div>
          <div class="form-grid three global-fields">
            <label class="field"><span>白名单应用</span><el-select v-model="draft.tools.desktop_actions.allowed_apps" multiple filterable allow-create default-first-option placeholder="如 Safari、Terminal" /></label>
            <label class="field"><span>URL Scheme</span><el-select v-model="draft.tools.desktop_actions.allowed_url_schemes" multiple filterable allow-create default-first-option placeholder="http / https" /></label>
            <label class="field"><span>URL 主机白名单</span><el-select v-model="draft.tools.desktop_actions.allowed_url_hosts" multiple filterable allow-create default-first-option placeholder="留空表示不限主机" /></label>
            <label class="field"><span>音量控制</span><el-switch v-model="draft.tools.desktop_actions.allow_volume" /></label>
            <label class="field"><span>剪贴板写入（A2 每次确认）</span><el-switch v-model="draft.tools.desktop_actions.allow_clipboard" /></label>
          </div>
          <div class="capability-hint">动作仍需设备在线并声明能力；锁屏或隐私暂停时设备端直接拒绝。</div>
        </div>

        <div class="global-card mt-16">
          <div class="global-head">
            <div>
              <h2>浏览器工作流（WEB-01）</h2>
              <p>打开页面、读取表单、填写与提交四命令的总闸门；提交类动作恒为 A2 每次确认。默认关闭。</p>
            </div>
            <el-switch v-model="draft.tools.browser_workflow.enabled" active-text="启用" />
          </div>
        </div>

        <div class="global-card mt-16">
          <div class="global-head">
            <div>
              <h2>出行管家（COMMUTE-01）</h2>
              <p>以常驻出发点计算当日首个带地点日程的建议出发时刻；启用必须填写出发点地址。依赖地图与日历就绪。</p>
            </div>
            <el-switch v-model="draft.tools.commute.enabled" active-text="启用" />
          </div>
          <div class="form-grid three global-fields">
            <label class="field"><span>出发点地址</span><el-input v-model="draft.tools.commute.origin" placeholder="如 济南市历下区…" :disabled="!draft.tools.commute.enabled" /></label>
            <label class="field"><span>出行方式</span><el-select v-model="draft.tools.commute.mode" :disabled="!draft.tools.commute.enabled"><el-option label="驾车" value="driving" /><el-option label="公交" value="transit" /><el-option label="步行" value="walking" /></el-select></label>
            <label class="field"><span>缓冲分钟</span><el-input-number v-model="draft.tools.commute.buffer_minutes" :min="0" :max="180" :disabled="!draft.tools.commute.enabled" /></label>
          </div>
        </div>

        <div class="global-card mt-16">
          <div class="global-head">
            <div>
              <h2>网页读取（fetch_webpage）</h2>
              <p>允许对话读取用户贴出的 http/https 链接正文（有界截断）。仅 L0/L1 会话生效，出站前做 DNS 解析并阻断内网地址，防 SSRF。默认关闭。</p>
            </div>
            <el-switch v-model="draft.tools.web_fetch.enabled" active-text="启用" />
          </div>
          <div class="form-grid three global-fields">
            <label class="field"><span>超时（ms）</span><el-input-number v-model="draft.tools.web_fetch.timeout_ms" :min="500" :max="30000" :step="500" :disabled="!draft.tools.web_fetch.enabled" /></label>
            <label class="field"><span>响应体上限（字节）</span><el-input-number v-model="draft.tools.web_fetch.max_bytes" :min="1024" :max="4194304" :step="65536" :disabled="!draft.tools.web_fetch.enabled" /></label>
            <label class="field"><span>正文上限（字符）</span><el-input-number v-model="draft.tools.web_fetch.max_chars" :min="500" :max="40000" :step="500" :disabled="!draft.tools.web_fetch.enabled" /></label>
            <label class="field"><span>最大重定向</span><el-input-number v-model="draft.tools.web_fetch.max_redirects" :min="0" :max="5" :disabled="!draft.tools.web_fetch.enabled" /></label>
          </div>
        </div>

        <div class="global-card mt-16">
          <div class="global-head">
            <div>
              <h2>联网搜索（web_search / 技能学习）</h2>
              <p>按关键词检索公开网页（返回标题/链接/摘要），并驱动「能力缺口主动学习」的后台研究。查询词会外发到搜索服务，仅 L0/L1 会话生效，L2 自守拒绝。默认关闭。</p>
            </div>
            <el-switch v-model="draft.tools.web_search.enabled" active-text="启用" />
          </div>
          <div class="form-grid three global-fields">
            <label class="field"><span>提供方</span><el-select v-model="draft.tools.web_search.provider" :disabled="!draft.tools.web_search.enabled"><el-option label="自动（有 Tavily 密钥用 Tavily，否则 DuckDuckGo）" value="auto" /><el-option label="DuckDuckGo（免费，可能限流）" value="duckduckgo" /><el-option label="Tavily（推荐，需密钥）" value="tavily" /></el-select></label>
            <label class="field"><span>Tavily 密钥环境变量名</span><el-input v-model="draft.tools.web_search.tavily_api_key_env" placeholder="如 ARIA_TAVILY_API_KEY" :disabled="!draft.tools.web_search.enabled" /></label>
            <label class="field"><span>每页结果数</span><el-input-number v-model="draft.tools.web_search.max_results" :min="1" :max="10" :disabled="!draft.tools.web_search.enabled" /></label>
            <label class="field"><span>超时（ms）</span><el-input-number v-model="draft.tools.web_search.timeout_ms" :min="500" :max="30000" :step="500" :disabled="!draft.tools.web_search.enabled" /></label>
          </div>
          <p class="hint-inline">Tavily 密钥本身不在此填写：请在服务端环境变量保存 key（如 ARIA_TAVILY_API_KEY），此处只填变量名；密钥绝不入库，修改环境变量后需重启服务。</p>
        </div>
      </el-tab-pane>

      <el-tab-pane label="语音服务" name="voice" class="scroll-pane">
        <div class="global-card">
          <div class="global-head">
            <div>
              <h2>语音识别（ASR）</h2>
              <p>语音转文字的提供方。保存即生效，无需重启服务；关闭后语音通道将提示「识别未配置」。</p>
            </div>
            <el-switch v-model="draft.voice.asr.enabled" active-text="启用" />
          </div>
          <template v-if="draft.voice.asr.enabled">
            <div class="form-grid three global-fields">
              <label class="field">
                <span>提供方</span>
                <el-select v-model="draft.voice.asr.provider" @change="onAsrProviderChange">
                  <el-option label="小米 MiMo · 云端" value="mimo" />
                  <el-option label="faster-whisper · 本地" value="faster_whisper" />
                  <el-option label="sherpa-onnx 流式 · 本地" value="sherpa_streaming" />
                </el-select>
              </label>
              <label class="field"><span>模型</span><el-input v-model="draft.voice.asr.model" :placeholder="draft.voice.asr.provider === 'mimo' ? 'mimo-v2.5-asr' : draft.voice.asr.provider === 'sherpa_streaming' ? '流式模型目录，如 models/sherpa-streaming-zipformer' : 'small / large-v3'" /></label>
              <label class="field"><span>识别语种</span><el-select v-model="draft.voice.asr.language"><el-option label="自动检测" value="auto" /><el-option label="中文" value="zh" /><el-option label="英文" value="en" /></el-select></label>
            </div>
            <div class="form-grid three global-fields">
              <label class="field"><span>识别费用币种</span><el-input v-model="draft.voice.asr.cost_currency" placeholder="例如 CNY" /></label>
              <label class="field"><span>单次识别费用上限</span><el-input v-model="draft.voice.asr.request_cost_ceiling" placeholder="留空为未知；免费需明确填 0" /></label>
            </div>
            <div class="config-note">每次整段识别或一个流式识别请求分别预留；流式喂入按同一请求处理。启用金额限额时需要明确费用上限，实际费用仍需账单核对。</div>
            <div v-if="draft.voice.asr.provider === 'mimo'" class="form-grid three global-fields">
              <label class="field"><span>Base URL</span><el-input v-model="draft.voice.asr.base_url" placeholder="https://api.xiaomimimo.com/v1" /></label>
              <label class="field"><span>密钥方式</span><el-select v-model="draft.voice.asr.secret_mode"><el-option label="直接填写" value="value" /><el-option label="环境变量引用" value="ref" /><el-option label="暂不配置" value="none" /></el-select></label>
              <label class="field">
                <span>API Key</span>
                <el-input
                  v-if="draft.voice.asr.secret_mode === 'value'"
                  v-model="draft.voice.asr.secret_value"
                  type="password"
                  show-password
                  placeholder="MiMo API Key"
                />
                <el-input v-else-if="draft.voice.asr.secret_mode === 'ref'" v-model="draft.voice.asr.secret_ref" placeholder="env:MIMO_API_KEY" />
                <el-input v-else model-value="—" disabled />
              </label>
            </div>
            <div v-else-if="draft.voice.asr.provider === 'sherpa_streaming'" class="form-grid three global-fields">
              <div class="capability-hint">
                <span>流式 Zipformer：说话期间逐帧识别、断句即出终稿（docs/04 §6.4 P1）。模型目录需含 encoder/decoder/joiner ONNX 与 tokens.txt，用 scripts/download_sherpa_model.sh 获取；pip 安装 sherpa-onnx（voice 可选依赖组）。L1/L2 均为本地识别。</span>
              </div>
            </div>
            <div v-else class="form-grid three global-fields">
              <label class="field">
                <span>设备</span>
                <el-select v-model="draft.voice.asr.device">
                  <el-option label="自动" value="auto" />
                  <el-option label="CPU" value="cpu" />
                  <el-option label="CUDA" value="cuda" />
                </el-select>
              </label>
              <label class="field"><span>Compute type</span><el-input v-model="draft.voice.asr.compute_type" placeholder="default / int8 / float16" /></label>
              <div class="capability-hint">
                <span>模型在第一次识别时延迟加载；L2 音频只会走该本地识别器。</span>
                <el-button size="small" :loading="testingVoiceAsr" @click="checkLocalAsrEnvironment">检查本地环境</el-button>
              </div>
            </div>
            <div
              v-if="draft.voice.asr.provider === 'faster_whisper' && voiceAsrCheck"
              class="connection-result"
              :class="{ success: voiceAsrCheck.ok, warning: !voiceAsrCheck.ok }"
            >
              <div class="connection-result-head">
                <strong>{{ voiceAsrCheck.message }}</strong>
                <el-tag size="small" :type="voiceAsrCheck.ok ? 'success' : 'warning'">
                  {{ voiceAsrCheck.ok ? '依赖可用' : '待安装' }}
                </el-tag>
              </div>
              <div class="connection-result-meta">
                <span>模型：{{ voiceAsrCheck.model }}</span>
                <span v-if="voiceAsrCheck.package_version">faster-whisper {{ voiceAsrCheck.package_version }}</span>
                <span>模型加载：未执行（自检不会下载/加载模型）</span>
              </div>
            </div>
          </template>
          <div v-else class="capability-hint">语音识别未启用：/ws/voice 通道收到语音会返回 voice.asr_unavailable。</div>
        </div>

        <div class="global-card compact-global">
          <div class="global-head">
            <div>
              <h2>语音合成（TTS）故障转移链</h2>
              <p>按顺序尝试：排在前面的为主通道，首段音频失败或空流时自动切换到下一家并冷却 60 秒。每句的输出格式由实际提供方声明，客户端逐句自适应。</p>
            </div>
            <div>
              <el-button size="small" @click="addVoiceTts('mimo')">+ MiMo</el-button>
              <el-button size="small" @click="addVoiceTts('senseaudio')">+ SenseAudio</el-button>
              <el-button size="small" @click="addVoiceTts('edge_tts')">+ edge-tts</el-button>
            </div>
          </div>
          <div v-if="!draft.voice.tts.length" class="capability-hint">
            未配置语音合成：语音回合会退化为纯文字（voice.tts_unavailable）。建议至少保留一家兜底（edge-tts 免费且无需密钥）。
          </div>
          <div v-for="(p, index) in draft.voice.tts" :key="index" class="route-card voice-tts-card">
            <div class="route-name">
              <strong>#{{ index + 1 }} {{ p.provider === 'mimo' ? 'MiMo' : p.provider === 'senseaudio' ? 'SenseAudio' : 'edge-tts' }}</strong>
              <el-tag v-if="index === 0" size="small" effect="plain">主通道</el-tag>
              <el-tag v-if="!p.enabled" size="small" type="info" effect="plain">已停用</el-tag>
            </div>
            <div class="form-grid three global-fields">
              <label class="field"><span>提供方</span><el-select v-model="p.provider" @change="onTtsProviderChange(p)"><el-option label="小米 MiMo（PCM 直出）" value="mimo" /><el-option label="SenseAudio（云端音色/克隆）" value="senseaudio" /><el-option label="edge-tts（免费兜底）" value="edge_tts" /></el-select></label>
              <label class="field"><span>音色</span>
                <el-select v-if="p.provider === 'mimo'" v-model="p.voice" filterable allow-create default-first-option placeholder="选择或输入音色"><el-option v-for="v in mimoVoiceOptions" :key="v" :label="v" :value="v" /></el-select>
                <el-select v-else-if="p.provider === 'senseaudio'" v-model="p.voice" filterable allow-create default-first-option placeholder="voice_id（可用声音管理里的克隆音色）"><el-option v-for="v in senseaudioVoiceOptions" :key="v.value" :label="v.label" :value="v.value" /></el-select>
                <el-select v-else v-model="p.voice" filterable allow-create default-first-option placeholder="选择或输入音色"><el-option v-for="v in edgeVoiceOptions" :key="v" :label="v" :value="v" /></el-select>
              </label>
              <label class="field"><span>启用</span><el-switch v-model="p.enabled" /></label>
            </div>
            <div class="form-grid three global-fields">
              <label class="field"><span>费用币种</span><el-input v-model="p.cost_currency" placeholder="例如 CNY" /></label>
              <label class="field"><span>单次合成费用上限</span><el-input v-model="p.request_cost_ceiling" placeholder="留空为未知，例如 0.01；免费需明确填 0" /></label>
            </div>
            <div class="config-note">每家提供方单独声明每次合成的费用上限。设备播报与语音回复启用金额限额时，缺少上限会停止合成；实际费用仍需账单核对。</div>
            <div v-if="p.provider !== 'edge_tts'" class="form-grid three global-fields">
              <label class="field"><span>模型</span><el-input v-model="p.model" :placeholder="p.provider === 'senseaudio' ? 'sensenova-tts-2.0' : 'mimo-v2.5-tts'" /></label>
              <label class="field"><span>Base URL</span><el-input v-model="p.base_url" :placeholder="p.provider === 'senseaudio' ? '留空 = 使用「声音管理」的连接' : 'https://api.xiaomimimo.com/v1'" /></label>
              <label class="field"><span>密钥方式</span><el-select v-model="p.secret_mode"><el-option v-if="p.provider === 'senseaudio'" label="跟随声音管理（推荐）" value="none" /><el-option label="直接填写" value="value" /><el-option label="环境变量引用" value="ref" /></el-select></label>
            </div>
            <div v-if="p.provider === 'senseaudio' && p.secret_mode === 'none'" class="form-grid three global-fields">
              <span class="field hint-inline">Key / Base URL / 模型留空时自动复用「声音管理」里的 SenseAudio 连接配置，仅需在此选择音色。</span>
            </div>
            <div v-if="p.provider !== 'edge_tts' && p.secret_mode === 'value'" class="form-grid three global-fields">
              <label class="field"><span>API Key</span><el-input v-model="p.secret_value" type="password" show-password :placeholder="p.provider === 'senseaudio' ? '覆盖「声音管理」的 Key（通常留空）' : 'MiMo API Key'" /></label>
              <span class="field" />
              <span class="field" />
            </div>
            <div v-else-if="p.provider !== 'edge_tts' && p.secret_mode === 'ref'" class="form-grid three global-fields">
              <label class="field"><span>环境变量引用</span><el-input v-model="p.secret_ref" :placeholder="p.provider === 'senseaudio' ? 'env:SENSEAUDIO_API_KEY' : 'env:MIMO_API_KEY'" /></label>
              <span class="field" />
              <span class="field" />
            </div>
            <div class="voice-tts-actions">
              <el-button size="small" :disabled="index === 0" @click="moveVoiceTts(index, -1)">上移</el-button>
              <el-button size="small" :disabled="index === draft.voice.tts.length - 1" @click="moveVoiceTts(index, 1)">下移</el-button>
              <el-button size="small" type="danger" plain @click="removeVoiceTts(index)">删除</el-button>
            </div>
          </div>
          <div class="capability-hint">
            隐私约束：MiMo 与 edge-tts 均为云端服务，不会接收 L2（私密）内容——L2 语音需要本地提供方（后续批次接入）。
          </div>
        </div>
      </el-tab-pane>

      <el-tab-pane label="模型服务" name="models" class="model-services-pane">
        <div class="global-card compact-global">
          <div class="global-head"><div><h2>模型费用限额</h2><p>按用户累计已登记模型调用，以 UTC 日/月计算；留空表示不设金额限额。启用后需要端点填写一致币种和完整价格，未知用量保留预留。估算不等于账单；未启用运行预算的调用不计入此限额。</p></div></div>
          <div class="form-grid three global-fields">
            <label class="field"><span>限额币种</span><el-input v-model="draft.cost_limits.currency" placeholder="如 CNY、USD" maxlength="3" /></label>
            <label class="field"><span>每日上限（留空为不限）</span><el-input-number v-model="draft.cost_limits.daily" :min="0" :max="1000000000" :step="1" controls-position="right" /></label>
            <label class="field"><span>每月上限（留空为不限）</span><el-input-number v-model="draft.cost_limits.monthly" :min="0" :max="1000000000" :step="10" controls-position="right" /></label>
          </div>
        </div>
        <div class="workspace-card">
          <aside class="models-column">
            <div class="column-head">
              <h2>模型列表</h2>
              <el-button type="primary" size="small" @click="addModel">＋ 添加模型</el-button>
            </div>
            <el-menu class="model-list" :default-active="String(activeModelTab)" @select="(key: any) => selectModel(Number(key))">
              <el-menu-item
                v-for="(m, i) in draft.models"
                :key="i"
                :index="String(i)"
                class="model-row"
                :class="{ active: activeModelTab === i }"
              >
                <span class="state-dot" :class="{ off: !m.enabled }"></span>
                <span class="model-copy">
                  <strong>{{ m.key || `模型 ${i + 1}` }}</strong>
                  <small>{{ m.model || '未填写模型名' }}</small>
                  <span class="model-roles">
                    <el-tag size="small" effect="plain" type="info">{{ modelKindLabels[m.kind] }}</el-tag>
                    <el-tag
                      v-for="role in modelUsageLabels(m.key)"
                      :key="role"
                      size="small"
                      effect="plain"
                      :type="role === '未参与路由' ? 'info' : role.includes('备用') ? 'warning' : 'primary'"
                    >{{ role }}</el-tag>
                  </span>
                </span>
                <span class="privacy-pill">{{ m.max_privacy_level }}</span>
              </el-menu-item>
            </el-menu>
            <div class="model-count">共 {{ draft.models.length }} 个模型</div>
          </aside>

          <main v-if="draft.models.length" class="editor">
            <div class="editor-head">
              <div class="editor-title">
                <span class="model-glyph">◇</span>
                <div>
                  <h2>{{ draft.models[activeModelTab].key || `模型 ${activeModelTab + 1}` }}</h2>
                  <p>{{ draft.models[activeModelTab].model || '未填写模型名' }}</p>
                </div>
              </div>
              <div class="editor-actions">
                <el-switch v-model="draft.models[activeModelTab].enabled" inline-prompt active-text="启用" inactive-text="停用" />
                <el-checkbox v-model="draft.models[activeModelTab].runs_local" border>本地</el-checkbox>
                <el-button type="danger" plain @click="removeModel(activeModelTab)">删除模型</el-button>
              </div>
            </div>

              <el-tabs v-model="activeSection" class="section-tabs">
                <el-tab-pane label="基本信息" name="basic">
                  <div class="editor-body form-section">
                  <div class="section-title"><h3>基本信息</h3><p>用于识别模型以及约束数据可发送的最高隐私等级。</p></div>
                  <div class="form-grid three">
                    <label class="field"><span>配置名称</span><el-input v-model="draft.models[activeModelTab].key" placeholder="sensenova_dialogue" /></label>
                    <label class="field"><span>模型名</span><el-input v-model="draft.models[activeModelTab].model" placeholder="deepseek-v4-flash" /></label>
                    <label class="field"><span>模型类型</span><el-select v-model="draft.models[activeModelTab].kind"><el-option v-for="item in modelKindOptions" :key="item.value" :label="item.label" :value="item.value" /></el-select></label>
                    <label class="field"><span>隐私上限</span><el-select v-model="draft.models[activeModelTab].max_privacy_level"><el-option v-for="level in ['L0','L1','L2','L3']" :key="level" :label="level" :value="level" /></el-select></label>
                  </div>
                  <div class="option-row">
                    <el-checkbox v-model="draft.models[activeModelTab].supports_json_mode">支持 JSON Mode</el-checkbox>
                    <el-checkbox v-model="draft.models[activeModelTab].supports_tool_calling">支持 Function Calling</el-checkbox>
                    <el-checkbox v-model="draft.models[activeModelTab].runs_local">本地运行</el-checkbox>
                  </div>
                  <div v-if="draft.models[activeModelTab].kind === 'text'" class="form-grid three">
                    <label class="field"><span>思考模式</span><el-select v-model="draft.models[activeModelTab].thinking_mode"><el-option label="Provider 默认" value="provider_default" /><el-option label="开启思考" value="enabled" /><el-option label="关闭思考" value="disabled" /></el-select></label>
                  </div>
                  </div>
                </el-tab-pane>

                <el-tab-pane label="连接配置" name="connection">
                  <div class="editor-body form-section">
                  <div class="section-title connection-title">
                    <div><h3>连接信息</h3><p>配置 Provider、接口地址与认证方式。</p></div>
                    <el-button type="primary" plain :loading="testingConnection" @click="testModelConnection">测试连接</el-button>
                  </div>
                  <div class="form-grid two">
                    <label class="field"><span>Provider</span><el-input v-model="draft.models[activeModelTab].provider" /></label>
                    <label class="field"><span>Base URL</span><el-input v-model="draft.models[activeModelTab].base_url" placeholder="https://token.sensenova.cn/v1" /></label>
                    <label class="field"><span>密钥方式</span><el-select v-model="draft.models[activeModelTab].secret_mode"><el-option label="直接填写" value="value" /><el-option label="环境变量引用" value="ref" /><el-option label="无密钥" value="none" /></el-select></label>
                    <label v-if="draft.models[activeModelTab].secret_mode === 'value'" class="field"><span>API Key</span><el-input v-model="draft.models[activeModelTab].secret_value" type="password" show-password placeholder="sk-..." /></label>
                    <label v-else-if="draft.models[activeModelTab].secret_mode === 'ref'" class="field"><span>环境变量</span><el-input v-model="draft.models[activeModelTab].secret_ref" placeholder="env:SENSENOVA_API_KEY" /></label>
                  </div>
                  <div v-if="draft.models[activeModelTab].runs_local" class="local-probe-hint">
                    <strong>本地服务探针</strong>
                    <code>{{ localModelsProbeUrl(draft.models[activeModelTab].base_url) }}</code>
                    <span>测试只读取模型列表，不会自动加载或下载模型。若使用 LM Studio + openai_compatible，运行时 Base URL 请填写 http://127.0.0.1:1234/v1。</span>
                  </div>
                  <div
                    v-if="connectionTest"
                    class="connection-result"
                    :class="{
                      success: connectionTest.ok && connectionTest.model_loaded !== false && connectionTest.model_available !== false,
                      warning: connectionTest.ok && (connectionTest.model_loaded === false || connectionTest.model_available === false),
                      error: !connectionTest.ok,
                    }"
                  >
                    <div class="connection-result-head">
                      <strong>{{ connectionTest.message }}</strong>
                      <span>{{ Math.round(connectionTest.latency_ms) }} ms</span>
                    </div>
                    <div class="connection-result-meta">
                      <span>探针：{{ connectionTest.probe_kind }}</span>
                      <span>目标：<code>{{ connectionTest.target_url }}</code></span>
                      <span v-if="connectionTest.error_type">错误：{{ connectionTest.error_type }}</span>
                    </div>
                    <div v-if="connectionTest.models.length" class="probe-models">
                      <span>本机模型</span>
                      <el-tag
                        v-for="item in connectionTest.models"
                        :key="item.key"
                        size="small"
                        effect="plain"
                        :type="item.loaded_instances > 0 ? 'success' : 'info'"
                      >
                        {{ item.display_name }}{{ item.loaded_instances > 0 ? ` · 已加载 ${item.loaded_instances}` : '' }}
                      </el-tag>
                    </div>
                  </div>
                  </div>
                </el-tab-pane>

                <el-tab-pane label="运行参数" name="runtime">
                  <div class="editor-body form-section">
                  <div class="section-title"><h3>当前模型运行参数</h3><p>只作用于当前选中的模型：请求超时、重试、上下文上限与成本估算。</p></div>
                  <div class="form-grid three">
                    <label class="field"><span>超时（ms）</span><el-input-number v-model="draft.models[activeModelTab].timeout_ms" :min="100" :max="120000" controls-position="right" /></label>
                    <label class="field"><span>重试次数</span><el-input-number v-model="draft.models[activeModelTab].max_retries" :min="0" :max="3" controls-position="right" /></label>
                    <label class="field"><span>max_tokens</span><el-input-number v-model="draft.models[activeModelTab].max_tokens" :min="1" :max="131072" controls-position="right" /></label>
                    <label class="field"><span>上下文 tokens</span><el-input-number v-model="draft.models[activeModelTab].max_context_tokens" :min="1" controls-position="right" /></label>
                    <label class="field"><span>使用本地分词文件</span><el-switch :model-value="!!draft.models[activeModelTab].context_tokenizer" @change="setNativeTokenizer" /></label>
                    <template v-if="draft.models[activeModelTab].context_tokenizer">
                      <label class="field"><span>分词文件 ID</span><el-input v-model="draft.models[activeModelTab].context_tokenizer!.id" placeholder="目录内的 ID.json" /></label>
                      <label class="field"><span>文件 SHA-256</span><el-input v-model="draft.models[activeModelTab].context_tokenizer!.sha256" placeholder="64 位小写十六进制指纹" /></label>
                      <label class="field"><span>计数安全系数</span><el-input-number v-model="draft.models[activeModelTab].context_tokenizer!.safety_multiplier" :min="1" :max="32" :step="0.05" /></label>
                      <label class="field"><span>协议预留 tokens</span><el-input-number v-model="draft.models[activeModelTab].context_tokenizer!.protocol_reserve_tokens" :min="256" :max="131072" /></label>
                    </template>
                    <label class="field"><span>计价币种（如 CNY、USD）</span><el-input v-model="draft.models[activeModelTab].cost_currency" placeholder="未填写时不跨端点汇总" maxlength="3" /></label>
                    <label class="field"><span>连接自检币种</span><el-input v-model="draft.models[activeModelTab].admin_probe_cost_currency" placeholder="例如 CNY" /></label>
                    <label class="field"><span>完整连接自检费用上限</span><el-input v-model="draft.models[activeModelTab].admin_probe_request_cost_ceiling" inputmode="decimal" placeholder="需明确报价；免费填 0" /></label>
                    <p class="hint-text">此报价仅用于一次连接自检：最多一次本地目录请求及一次文本推理，不重试。需填写币种和上限；免费需明确填 0。图片/视频模型的账号自检使用文本模型，不能沿用媒体报价；未知实际账单保留预留费用。</p>
                    <label class="field"><span>输入单价 / 百万 tokens（留空为未知）</span><el-input-number v-model="draft.models[activeModelTab].input_cost_per_million" :min="0" :step="0.01" controls-position="right" /></label>
                    <label class="field"><span>输出单价 / 百万 tokens（留空为未知）</span><el-input-number v-model="draft.models[activeModelTab].output_cost_per_million" :min="0" :step="0.01" controls-position="right" /></label>
                    <template v-if="draft.models[activeModelTab].kind !== 'text'">
                      <label class="field"><span>单次分析/生成费用上限</span><el-input v-model="draft.models[activeModelTab].request_cost_ceiling" placeholder="留空为未知，例如 0.01" /></label>
                      <label class="field"><span>单次结果查询费用上限</span><el-input v-model="draft.models[activeModelTab].query_cost_ceiling" placeholder="留空为未知，例如 0.001" /></label>
                      <p class="field">按上述币种填写能覆盖全部参数的单次请求上限。结果查询按最大重试次数预留；用量未知时保留预留，估算不等于账单。</p>
                    </template>
                  </div>
                  </div>
                </el-tab-pane>
              </el-tabs>
          </main>

          <div v-else class="empty-editor"><el-empty description="还没有模型"><el-button type="primary" @click="addModel">添加模型</el-button></el-empty></div>
        </div>
      </el-tab-pane>
      </el-tabs>
    </div>
    </template>
  </section>
</template>

<style scoped>
.models-page { --ink:var(--text); --sub:var(--muted); --border:var(--line); --surface:var(--panel); --soft:var(--panel2); --brand:var(--accent); --brand-soft:var(--accent-soft); --green:var(--success); color:var(--ink); background:var(--bg); min-height:0; height:100%; box-sizing:border-box; padding:16px 22px 0; display:flex; flex-direction:column; gap:14px; overflow:hidden; }
.tabs-with-actions { display:flex; align-items:stretch; gap:12px; flex:1; min-height:0; overflow:hidden; }
.tabs-with-actions .main-tabs { flex:1; min-width:0; }
.tabs-actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.tab-meta { display:grid; gap:5px; min-width:100px; }
.tab-meta span { color:var(--sub); font-size:11px; }
.tab-meta strong,.tab-meta code { color:var(--ink); font-size:13px; }

.summary-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:14px; flex-shrink:0; }
.summary-grid article { min-height:90px; display:flex; align-items:center; gap:13px; padding:18px; background:var(--surface); border:1px solid var(--border); border-radius:12px; box-shadow:0 5px 18px rgba(36,50,82,.035); }
.summary-grid article>div { display:grid; gap:5px; }
.summary-grid small { color:var(--sub); font-size:11px; }
.summary-grid strong { font-size:19px; }
.summary-grid b { margin-left:auto; color:var(--success-text); background:var(--success-bg); padding:3px 8px; border-radius:var(--radius-pill); font-size:10px; }
.summary-icon,.model-glyph { display:grid; place-items:center; width:42px; height:42px; border-radius:12px; color:var(--brand); background:var(--brand-soft); font-size:22px; flex:0 0 auto; }
.workspace-card,.global-card { background:var(--surface); border:1px solid var(--border); border-radius:13px; box-shadow:0 8px 24px rgba(36,50,82,.035); }
.workspace-card { display:grid; grid-template-columns:330px minmax(0,1fr); min-height:0; height:100%; overflow:hidden; box-sizing:border-box; }
.models-column { min-width:0; min-height:0; border-right:1px solid var(--border); display:flex; flex-direction:column; overflow:hidden; }
.column-head { min-height:68px; padding:16px 18px; display:flex; align-items:center; justify-content:space-between; border-bottom:1px solid var(--border); flex-shrink:0; }
.column-head h2,.editor h2 { margin:0; font-size:15px; }
.model-list { display:grid; align-content:start; flex:1; min-height:0; overflow-y:auto; border-right:0; background:var(--panel); }
.model-row { width:100%; height:auto; line-height:normal; border:0; border-bottom:1px solid var(--line); border-radius:0; background:var(--panel); color:var(--ink); display:grid; grid-template-columns:8px minmax(0,1fr) auto; gap:12px; align-items:center; text-align:left; padding:18px 18px !important; }
.model-row:hover { background:var(--panel2); }
.model-row.active,.model-row.is-active { color:var(--ink); background:var(--accent-soft); box-shadow:inset 3px 0 var(--brand); }
.state-dot { width:8px; height:8px; border-radius:50%; background:var(--green); }
.state-dot.off { background:var(--muted); }
.model-copy { min-width:0; display:grid; gap:5px; }
.model-copy strong,.model-copy small { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.model-copy strong { font-size:12px; }
.model-copy small { color:var(--sub); font-size:10px; }
.model-roles { display:flex; gap:4px; flex-wrap:wrap; margin-top:2px; }
.model-roles :deep(.el-tag) { height:18px; padding:0 5px; font-size:9px; }
.privacy-pill { color:var(--accent); background:var(--accent-soft); border-radius:var(--radius-xs); padding:4px 7px; font-size:10px; }
.model-count { margin-top:auto; padding:18px; color:var(--sub); font-size:11px; border-top:1px solid var(--border); }
.editor { min-width:0; display:grid; grid-template-rows:auto minmax(0,1fr) auto; height:100%; }
.editor-head { min-height:86px; padding:18px 24px; display:flex; align-items:center; justify-content:space-between; gap:20px; }
.editor-title { display:flex; align-items:center; gap:13px; min-width:0; }
.editor-title p { margin:5px 0 0; color:var(--sub); font-size:11px; }
.editor-actions { display:flex; align-items:center; gap:9px; }
.section-tabs { min-width:0; height:100%; display:flex; flex-direction:column; }
.section-tabs :deep(.el-tabs) { display:flex; flex-direction:column; height:100%; }
.section-tabs :deep(.el-tabs__header) { margin:0; padding:0 24px; border-bottom:1px solid var(--border); flex-shrink:0; }
.section-tabs :deep(.el-tabs__nav-wrap::after) { display:none; }
.section-tabs :deep(.el-tabs__item) { height:46px; padding:0 18px; color:var(--muted); font-size:12px; }
.section-tabs :deep(.el-tabs__item.is-active) { color:var(--brand); font-weight:600; }
.section-tabs :deep(.el-tabs__content) { flex:1; overflow:auto; min-height:0; }
.main-tabs { min-width:0; flex:1; overflow:hidden; display:flex; flex-direction:column; }
.main-tabs--navigation-hidden > :deep(.el-tabs__header) { display:none; }
.main-tabs :deep(.el-tabs) { display:flex; flex-direction:column; height:100%; }
.main-tabs :deep(.el-tabs__header) { margin:0 0 14px; border-bottom:1px solid var(--border); flex-shrink:0; }
.main-tabs :deep(.el-tabs__nav-wrap::after) { display:none; }
.main-tabs :deep(.el-tabs__item) { height:46px; padding:0 18px; color:var(--muted); font-size:13px; }
.main-tabs :deep(.el-tabs__item.is-active) { color:var(--brand); font-weight:600; }
.main-tabs :deep(.el-tabs__content) { flex:1; overflow:hidden; min-height:0; display:flex; flex-direction:column; }
.main-tabs :deep(.el-tab-pane) { flex:1; min-height:0; }
.main-tabs :deep(.scroll-pane) { height:100%; overflow-y:auto; padding-bottom:16px; box-sizing:border-box; }
.main-tabs :deep(.model-services-pane) { height:100%; overflow:hidden; }
.main-tabs :deep(.el-tabs__active-bar) { background:var(--brand); height:2px; }
.editor-body { padding:26px 26px 30px; }
.form-section { display:grid; gap:22px; }
.section-title h3 { margin:0; font-size:14px; }
.section-title p { margin:6px 0 0; color:var(--sub); font-size:11px; }
.connection-title { display:flex; align-items:flex-start; justify-content:space-between; gap:18px; }
.local-probe-hint { display:flex; align-items:center; gap:8px; flex-wrap:wrap; padding:11px 13px; border:1px dashed var(--info-border); border-radius:var(--radius-sm); background:var(--panel2); color:var(--sub); font-size:10px; }
.local-probe-hint strong { color:var(--info-text); }
.local-probe-hint code { color:var(--accent); background:var(--accent-soft); padding:3px 6px; border-radius:var(--radius-xs); }
.connection-result { display:grid; gap:9px; padding:13px 14px; border:1px solid var(--border); border-radius:var(--radius-md); background:var(--panel2); }
.connection-result.success { border-color:var(--success-border); background:var(--success-bg); }
.connection-result.warning { border-color:var(--warning-border); background:var(--warning-bg); }
.connection-result.error { border-color:var(--danger-border); background:var(--danger-bg); }
.connection-result-head { display:flex; align-items:center; justify-content:space-between; gap:16px; }
.connection-result-head strong { font-size:12px; }
.connection-result-head span { color:var(--sub); font-size:10px; }
.connection-result-meta { display:flex; gap:12px; flex-wrap:wrap; color:var(--sub); font-size:10px; }
.connection-result-meta code { color:var(--accent); }
.probe-models { display:flex; align-items:center; gap:6px; flex-wrap:wrap; padding-top:2px; }
.probe-models>span { color:var(--sub); font-size:10px; margin-right:2px; }
.form-grid { display:grid; gap:18px 20px; }
.form-grid.two { grid-template-columns:repeat(2,minmax(0,1fr)); }
.form-grid.three { grid-template-columns:repeat(3,minmax(0,1fr)); }
.field { min-width:0; display:grid; gap:7px; }
.field span { color:var(--muted); font-size:10px; }
.field :deep(.el-select),.field :deep(.el-input-number) { width:100%; }
.option-row { display:flex; gap:20px; color:var(--muted); font-size:11px; padding-top:4px; }
.option-row :deep(.el-checkbox) { margin-right:0; }
.route-list { display:grid; gap:12px; }
.route-card { display:grid; grid-template-columns:90px minmax(180px,1fr) minmax(260px,1.35fr) 120px; gap:14px; align-items:start; padding:18px; border:1px solid var(--border); border-radius:var(--radius-md); background:var(--panel2); }
.voice-tts-card { display:block; }
.voice-tts-card .route-name { display:flex; gap:10px; align-items:center; margin-bottom:12px; }
.voice-tts-actions { display:flex; gap:8px; justify-content:flex-end; margin-top:12px; }
.form-actions { display:flex; gap:10px; align-items:center; }
.ha-policy-card { display:grid; gap:14px; padding:16px; border:1px solid var(--border); border-radius:var(--radius-md); background:var(--panel2); }
.ha-policy-head { display:flex; align-items:center; gap:12px; }
.ha-policy-head code { color:var(--accent); background:var(--accent-soft); padding:5px 8px; border-radius:var(--radius-xs); }
.ha-policy-head :deep(.el-switch) { margin-left:auto; }
.ha-attributes { grid-column:1 / -1; }
.route-name { display:grid; gap:4px; padding-top:4px; }
.route-name strong { font-size:12px; }
.route-name span { color:var(--sub); font-size:9px; }
.global-card { padding:20px; display:grid; gap:18px; }
.global-head { display:flex; align-items:flex-start; justify-content:space-between; gap:20px; }
.global-head h2 { margin:0; font-size:15px; }
.global-head p { margin:6px 0 0; color:var(--sub); font-size:11px; line-height:1.6; }
.global-fields { max-width:900px; }
.compact-global { padding-bottom:22px; }
.capability-hint { color:var(--sub); background:var(--soft); border:1px dashed var(--border); border-radius:var(--radius-sm); padding:10px 12px; font-size:11px; line-height:1.6; }
.hint-inline { color:var(--sub); font-size:11px; line-height:1.6; align-self:center; }
.json-card { padding:0; overflow:auto; flex:1; min-height:0; }
.json-card .global-head { padding:20px 22px 0; }
.json-editor { padding:22px 24px; }
.json-editor :deep(textarea) { min-height:410px; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; line-height:1.55; }
.empty-editor { display:grid; place-items:center; align-content:center; gap:8px; color:var(--sub); min-height:0; height:100%; }
.empty-editor strong { color:var(--ink); }
.empty-editor p { margin:0 0 6px; font-size:12px; }

.live-status { color:var(--success-text) !important; }
.status-dot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:6px; }
.status-dot.ok { background:var(--success); }
.status-dot.fail { background:var(--danger); }
.test-status { display:flex; align-items:center; gap:8px; padding:10px 14px; border-radius:var(--radius-sm); font-size:13px; }
.test-status.success { background:var(--success-bg); color:var(--success-text); }
.test-status.error { background:var(--danger-bg); color:var(--danger-text); }
.test-status .latency { margin-left:auto; color:var(--muted); font-size:11px; }
.step-ok { color:var(--success-text); }
.step-fail { color:var(--danger-text); }

.mt-8 { margin-top: var(--space-2); }
.mt-12 { margin-top: var(--space-3); }
.mt-16 { margin-top: var(--space-4); }

@media (max-width:1180px) {
  .summary-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .workspace-card { grid-template-columns:270px minmax(0,1fr); }
  .form-grid.three { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .route-card { grid-template-columns:80px 1fr 1fr; }
  .route-card .field:last-child { grid-column:2 / -1; }
}
@media (max-width:820px) {
  .models-page { padding:18px; }

  .workspace-card { grid-template-columns:1fr; }
  .models-column { border-right:0; border-bottom:1px solid var(--border); }
  .model-list { display:flex; overflow-x:auto; }
  .model-row { min-width:210px; border-right:1px solid var(--line); }
  .model-count { display:none; }
  .editor-head { align-items:flex-start; flex-direction:column; }
  .form-grid.two,.form-grid.three,.route-card { grid-template-columns:1fr; }
  .route-card .field:last-child { grid-column:auto; }
}
/* 内容随页面滚动，避免窄屏页头挤占固定高度后截断编辑器。模型列表独立限高。 */
.models-page { height:auto; overflow:visible; }
.tabs-with-actions, .main-tabs { flex:none; overflow:visible; }
.main-tabs :deep(.el-tabs__content), .main-tabs :deep(.scroll-pane), .main-tabs :deep(.model-services-pane) { height:auto; overflow:visible; }
.main-tabs :deep(.el-tab-pane) { flex:none; }
.workspace-card { height:auto; min-height:560px; margin-top:16px; }
.editor { height:auto; display:block; }
.section-tabs { height:auto; display:block; }
.section-tabs :deep(.el-tabs__content) { overflow:visible; }
.model-list { max-height:640px; }
.json-card { min-height:400px; }
</style>
