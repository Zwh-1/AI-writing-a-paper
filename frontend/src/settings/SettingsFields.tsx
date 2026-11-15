import { useId, useState } from "react";

type Row = Record<string, any>;
const names: Record<string, string> = {
  approved_roots: "允许读取的本地目录",
  connection_id: "连接名称",
  folder_scope: "允许读取的文件路径",
  library_scope: "Zotero 资料库范围",
  institution: "适用学校",
  local_model: "本地模型",
  repositories: "允许读取的代码仓库",
  repo_scope: "代码仓库名称",
  runs: "测试运行记录",
  scenarios: "浏览器检查场景",
  dataset_scope: "数据集范围",
  queries: "已登记的查询",
  execution_enabled: "允许隔离运行代码",
  engine_path: "本地编译器路径",
  tex_image: "隔离编译镜像",
  storage_scope: "存储范围",
  approved_root_id: "本地目录名称",
  relative_path: "目录内的文件路径",
  max_calls: "最多调用次数",
  max_model_bytes: "提供给模型的内容上限（字节）",
  required_agent_capabilities: "允许使用的项目能力",
  business_argument_maps: "业务输入对应关系",
  job_contracts: "远端任务的状态与取消方式",
  knowledge: "文献与知识",
  document: "论文正文",

  url: "服务地址",
  endpoint: "服务地址",
  base_url: "接口地址",
  name: "名称",
  title: "标题",
  description: "说明",
  content: "内容",
  text: "文字内容",
  value: "值",
  type: "类型",
  kind: "类型",
  id: "编号",
  status: "状态",
  state: "状态",
  message: "说明",
  error: "错误说明",
  error_code: "错误编号",
  ready: "是否就绪",
  available: "是否可用",
  enabled: "是否启用",
  provider: "服务来源",
  configured: "是否已配置",
  key_configured: "是否已保存凭据",
  key: "标识",
  healthy: "运行正常",
  detail: "详细说明",
  details: "详情",
  checked_at: "检查时间",
  created_at: "创建时间",
  updated_at: "更新时间",
  source: "来源",
  source_url: "依据网址",
  source_refs: "关联资料",
  file_id: "资料编号",
  section_id: "章节编号",
  project_id: "项目编号",
  task_id: "任务编号",
  task_kind: "任务类型",
  query: "查询内容",
  question: "研究问题",
  count: "数量",
  limit: "数量上限",
  offset: "起始位置",
  result: "结果",
  results: "结果列表",
  items: "条目",
  data: "内容",
  metadata: "附加信息",
  output: "输出内容",
  input: "输入内容",
  warnings: "注意事项",
  reason: "原因",
  reasons: "逐项依据",
  note: "备注",
  revision: "版本",
  model: "模型",
  currency: "币种",
  amount: "金额",
  total: "合计",
  totals: "汇总",
  cost: "费用",
  receipt_id: "服务商凭证编号",
  request_id: "请求编号",
  evidence: "账单依据",
  billed_at: "计费时间",
  captured_at: "报价获取时间",
  pricing_ref: "价格依据",
  terms_ref: "服务使用条件依据",
  price_per_call: "每次调用预留上限",
  max_cost: "累计费用上限",
  allowed_origins: "允许连接的网址来源",
  allow_private: "允许访问本机或内网服务",
  include_sources: "调用时附带已批准的原文",
  access_model: "服务计费方式",
  subscription_required: "需要订阅或会员",
  max_request_bytes: "单次请求大小上限（字节）",
  protocol: "传输协议",
  request_template: "请求字段映射",
  response_template: "返回字段映射",
  allowed_operations: "允许的工具",
  allowed_stages: "允许的使用场景",
  resource_scopes: "允许读取的资源路径",
  write_operations: "允许写入的工具",
  read_only: "仅允许读取",
  operation_prices: "各工具的价格与额度",
  business_ids: "可使用的业务",
  business_operations: "业务与工具对应关系",
  timeout_seconds: "执行超时（秒）",
  max_result_bytes: "结果大小上限（字节）",
  long_task: "远端任务设置",
  status_tool: "查询状态的工具",
  cancel_tool: "取消任务的工具",
  poll_seconds: "状态查询间隔（秒）",
  annotations: "批注",
  references: "书目",
  files: "资料",
  assets: "资产",
  permissions: "权限",
  subject: "使用者",
  expires_at: "有效期",
  revoked: "是否撤销",
  mode: "执行方式",
  file_ref: "备份文件",
  artifact_id: "资产编号",
  sha256: "文件校验值",
  bytes: "大小（字节）",
  size: "文件大小",
  pages: "页数",
  blocks: "结构块数",
  exit_code: "退出状态",
  stdout: "运行输出",
  stderr: "错误输出",
  docker_available: "Docker 是否可用",
  image_available: "绘图镜像是否可用",
  plot_image_ready: "绘图镜像是否就绪",
  path: "路径",
  version: "版本",
  command: "程序路径",
  outcome: "执行结果",
  reservation: "预留金额",
  reserved: "已预留金额",
  budget_occupation: "预算占用",
  checked_citations: "已检查引用数",
  supported_citations: "有依据的引用数",
  critical_omissions: "重要遗漏数",
  unsupported_claims: "无依据断言数",
  author_edit_characters: "人工修改字数",
  case_id: "样本名称",
  answerability: "资料是否足以回答",
  gold: "人工原文标注",
  annotator: "标注人",
  start: "起始字符位置",
  end: "结束字符位置",
  quote: "原文摘录",
  claims: "主张",
  annotation: "人工评价",
  action: "处理方式",
  input_responses: "补充答案",
  schema: "表单要求",
  purpose: "使用目的",
  operation: "工具操作",
  arguments: "输入内容",
  target: "操作目标",
  entries: "记录",
  target_json: "操作目标",
  expected_revision: "当前版本",
  filename: "文件名称",
  format: "文件格式",
  language: "语言",
  languages: "语言列表",
  prompt: "处理要求",
  max_results: "最多返回条数",
  strategy: "处理方式",
  tool_name: "工具名称",
  duration_ms: "耗时（毫秒）",
  response: "服务返回",
  supported_estimate: "有依据的估算",
  input_tokens: "输入用量",
  output_tokens: "输出用量",
  evidence_id: "依据编号",
  amount_basis: "金额依据",
  unit: "计价单位",
  input_price: "输入单价",
  output_price: "输出单价",
  image_price: "每张图片单价",
  client_request_id: "本机请求编号",
  remote_id: "服务商响应编号",
  provider_request_id: "服务商请求编号",
  imported_at: "导入时间",
  document_sha256: "原始文件校验值",
  basis: "计价依据",
  request_hash: "请求校验值",
  provider_url: "服务地址",
  checked: "已检查",
  success: "是否成功",
  ok: "是否正常",
  installed: "是否已安装",
  connected: "是否已连接",
  dependencies: "运行组件",
  found: "是否找到",
  source_id: "原文编号",
  page: "页码",
  text_start: "起始字符位置",
  text_end: "结束字符位置",
  answer: "答案",
  terms: "术语",
  memory: "记忆内容",
  domain: "研究领域",
  doi: "DOI",
  author: "作者",
  authors: "作者",
  year: "年份",
  tags: "标签",
  notes: "备注",
  target_ref: "目标资料",
  required: "是否必填",
  properties: "填写项目",
  free: "免费",
  api: "接口服务",
  demo: "演示",
  free_api: "免费接口",
  metered_api: "按调用量计费",
  research: "研究",
  chat: "对话",
  collect_materials: "资料整理",
  completed: "已完成",
  succeeded: "已完成",
  failed: "失败",
  pending: "待处理",
  running: "运行中",
  unknown: "待核实",
  cancelled: "已取消",
  accept: "确认提供",
  decline: "拒绝提供",
  unlabelled: "尚未标注",
  answerable: "可以回答",
  unanswerable: "无法回答",
  partially_answerable: "部分可以回答",
  per_million_tokens: "每百万用量",
  per_image: "每张图片",
  args: "启动参数",
  timeout: "超时时间",
  healthy_workers: "正常执行器数",
  reachable: "是否可连接",
  status_code: "响应状态",
  engine: "运行引擎",
  local_container: "本机隔离环境",
  method: "请求方式",
  arguments_mapping: "输入字段映射",
  response_mapping: "返回字段映射",
  $arguments: "引用输入字段路径",
  $response: "引用返回字段路径",
  $json: "转为文本",
  $parse_json: "读取结构化内容",
};
export const fieldLabel = (key: string, title?: string) =>
  names[key] || title || key.replaceAll("_", " ");
const parse = (text: string, fallback: any = {}) => {
  try {
    return JSON.parse(text);
  } catch {
    return fallback;
  }
};

export function FriendlyData({ value }: { value: any }) {
  const [all, setAll] = useState(false);
  if (typeof value === "string" && /^[\s]*[\[{]/.test(value)) {
    try {
      return <FriendlyData value={JSON.parse(value)} />;
    } catch {
      /* A text result remains text. */
    }
  }
  if (value === null || value === undefined || value === "")
    return <span className="muted">未提供</span>;
  if (typeof value === "boolean") return <span>{value ? "是" : "否"}</span>;
  if (typeof value !== "object")
    return (
      <span style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
        {typeof value === "string" ? names[value] || value : String(value)}
      </span>
    );
  if (Array.isArray(value))
    return (
      <div className="friendly-data">
        {!value.length ? (
          <span className="muted">暂无记录</span>
        ) : (
          (all ? value : value.slice(0, 20)).map((item, index) => (
            <article key={index}>
              <strong>
                {index + 1}. {item?.title || item?.name || ""}
              </strong>
              <FriendlyData value={item} />
            </article>
          ))
        )}
        {value.length > 20 && (
          <button className="btn" type="button" onClick={() => setAll(!all)}>
            {all ? "收起" : `显示全部 ${value.length} 项`}
          </button>
        )}
      </div>
    );
  return (
    <div className="friendly-data">
      <dl>
        {Object.entries(value).map(([key, item]) => (
          <div key={key}>
            <dt>{fieldLabel(key)}</dt>
            <dd>
              {item && typeof item === "object" ? (
                <details>
                  <summary>
                    查看{Array.isArray(item) ? ` ${item.length} 项` : "详情"}
                  </summary>
                  <FriendlyData value={item} />
                </details>
              ) : (
                <FriendlyData value={item} />
              )}
            </dd>
          </div>
        ))}
      </dl>
      {!Object.keys(value).length && <span className="muted">暂无内容</span>}
    </div>
  );
}

export function formDefault(schema: Row = {}): any {
  schema = resolveSchema(schema);
  const variants = schema.oneOf || schema.anyOf;
  if (Array.isArray(variants) && variants.length)
    return formDefault(
      variants.find((item: Row) => item.type !== "null") || variants[0],
    );
  if (Array.isArray(schema.type))
    schema = {
      ...schema,
      type: schema.type.find((item: string) => item !== "null") || "null",
    };
  if ("const" in schema) return schema.const;
  if ("default" in schema) return schema.default;
  if (schema.type === "object" || schema.properties)
    return Object.fromEntries(
      Object.entries(schema.properties || {})
        .filter(
          ([key, child]) =>
            schema.required?.includes(key) || "default" in (child as Row),
        )
        .map(([key, child]) => [key, formDefault(child as Row)]),
    );
  if (schema.type === "array") return [];
  if (schema.enum) return schema.enum[0];
  if (schema.type === "boolean") return false;
  if (schema.type === "number" || schema.type === "integer")
    return schema.minimum ?? 0;
  return schema.type === "null" ? null : "";
}

export function TextFields({
  value,
  onChange,
  schema,
  label = "配置",
  disabled = false,
}: {
  value: string;
  onChange: (value: string) => void;
  schema?: Row;
  label?: string;
  disabled?: boolean;
}) {
  return (
    <fieldset className="friendly-fields" disabled={disabled}>
      <legend>{label}</legend>
      <Fields
        value={parse(value, schema?.type === "array" ? [] : {})}
        onChange={(next) => onChange(JSON.stringify(next))}
        schema={schema ? resolveSchema(schema) : undefined}
        label={label}
        root
      />
    </fieldset>
  );
}

// Resolve local references only. The server remains responsible for full validation.
function resolveSchema(
  schema: Row,
  root: Row = schema,
  seen: string[] = [],
): Row {
  let resolved = { ...schema };
  if (typeof schema.$ref === "string" && schema.$ref.startsWith("#/")) {
    if (seen.includes(schema.$ref))
      return { type: "object", description: "逐项添加这一组需要的内容。" };
    const target = schema.$ref
      .slice(2)
      .split("/")
      .reduce(
        (object: Row | undefined, key: string) =>
          object?.[key.replaceAll("~1", "/").replaceAll("~0", "~")],
        root,
      );
    if (target)
      resolved = {
        ...resolveSchema(target, root, [...seen, schema.$ref]),
        ...schema,
        $ref: undefined,
      };
  }
  if (Array.isArray(resolved.allOf)) {
    for (const part of resolved.allOf) {
      const item = resolveSchema(part, root, seen);
      resolved = {
        ...resolved,
        ...item,
        properties: { ...resolved.properties, ...item.properties },
        required: [
          ...new Set([...(resolved.required || []), ...(item.required || [])]),
        ],
      };
    }
    delete resolved.allOf;
  }
  const nextSeen = schema.$ref ? [...seen, schema.$ref] : seen;
  if (resolved.properties)
    resolved.properties = Object.fromEntries(
      Object.entries(resolved.properties).map(([key, item]) => [
        key,
        resolveSchema(item as Row, root, nextSeen),
      ]),
    );
  if (resolved.items && !Array.isArray(resolved.items))
    resolved.items = resolveSchema(resolved.items, root, nextSeen);
  for (const keyword of ["oneOf", "anyOf"])
    if (Array.isArray(resolved[keyword]))
      resolved[keyword] = resolved[keyword].map((item: Row) =>
        resolveSchema(item, root, nextSeen),
      );
  return resolved;
}

function Fields({
  value,
  onChange,
  schema = {},
  label,
  root = false,
  required = false,
}: {
  value: any;
  onChange: (value: any) => void;
  schema?: Row;
  label: string;
  root?: boolean;
  required?: boolean;
}) {
  const id = useId();
  const [newKey, setNewKey] = useState("");
  const [newType, setNewType] = useState("string");
  const [variantIndex, setVariantIndex] = useState<number | null>(null);
  const alternatives: Row[] = schema.oneOf || schema.anyOf || [];
  const variants = alternatives.filter((option) => option.type !== "null");
  if (variants.length) {
    const variant =
      (variantIndex === null ? undefined : variants[variantIndex]) ||
      variants.find(
        (option) =>
          option.enum?.includes(value) ||
          option.type === (Array.isArray(value) ? "array" : typeof value),
      ) ||
      variants[0];
    return (
      <div className="friendly-fields">
        {variants.length > 1 && (
          <label>
            {label}的填写方式
            <select
              aria-label={label + "的填写方式"}
              value={variants.indexOf(variant)}
              onChange={(event) => {
                setVariantIndex(Number(event.target.value));
                onChange(formDefault(variants[Number(event.target.value)]));
              }}
            >
              {variants.map((option, index) => (
                <option key={index} value={index}>
                  {option.title ||
                    (
                      {
                        object: "分项填写",
                        array: "添加多项",
                        number: "数字",
                        integer: "整数",
                        boolean: "开关",
                        string: "文字",
                      } as Row
                    )[option.type] ||
                    `方式 ${index + 1}`}
                </option>
              ))}
            </select>
          </label>
        )}
        <Fields
          value={value}
          onChange={onChange}
          schema={{ ...schema, ...variant, oneOf: undefined, anyOf: undefined }}
          label={label}
          root={root}
          required={required}
        />
      </div>
    );
  }
  if ("const" in schema)
    return (
      <p>
        {label}：<FriendlyData value={schema.const} />
      </p>
    );
  const type =
    (Array.isArray(schema.type)
      ? schema.type.find((item: string) => item !== "null")
      : schema.type) ||
    (Array.isArray(value)
      ? "array"
      : value === null || value === undefined
        ? schema.properties
          ? "object"
          : "string"
        : typeof value);
  if (type === "object" || schema.properties) {
    const object: Row =
      value && !Array.isArray(value) && typeof value === "object" ? value : {};
    const properties: Row = schema.properties || {};
    const keys = [
      ...new Set([...Object.keys(properties), ...Object.keys(object)]),
    ];
    const content = (
      <div className="friendly-fields">
        {schema.description && <small>{schema.description}</small>}
        {keys.map((key) => (
          <Fields
            key={key}
            label={fieldLabel(key, properties[key]?.title)}
            schema={
              properties[key] ||
              (typeof schema.additionalProperties === "object"
                ? schema.additionalProperties
                : undefined)
            }
            value={object[key]}
            required={schema.required?.includes(key)}
            onChange={(next) => {
              const updated = { ...object };
              if (next === undefined) delete updated[key];
              else updated[key] = next;
              onChange(updated);
            }}
          />
        ))}
        {schema.additionalProperties !== false && (
          <details>
            <summary>添加其他填写项</summary>
            <div className="friendly-array-actions">
              <label>
                项目名称
                <input
                  aria-label={`${label}新增项目名称`}
                  value={newKey}
                  onChange={(event) => setNewKey(event.target.value)}
                  placeholder="按服务要求填写字段名称"
                />
              </label>
              <label>
                填写类型
                <select
                  value={newType}
                  onChange={(event) => setNewType(event.target.value)}
                >
                  <option value="string">文字</option>
                  <option value="number">数字</option>
                  <option value="boolean">开关</option>
                  <option value="array">列表</option>
                  <option value="object">分组</option>
                </select>
              </label>
              <button
                className="btn"
                type="button"
                disabled={
                  !newKey.trim() || Object.hasOwn(object, newKey.trim())
                }
                onClick={() => {
                  onChange({
                    ...object,
                    [newKey.trim()]: formDefault({ type: newType }),
                  });
                  setNewKey("");
                }}
              >
                添加项目
              </button>
            </div>
          </details>
        )}
        {!keys.length && schema.additionalProperties === false && (
          <p className="muted">此操作无需填写参数。</p>
        )}
      </div>
    );
    return root ? (
      content
    ) : (
      <fieldset>
        <legend>
          {label}
          {required ? " *" : ""}
        </legend>
        {content}
        {!required && value !== undefined && (
          <button
            type="button"
            className="btn"
            onClick={() => onChange(undefined)}
          >
            移除此项
          </button>
        )}
      </fieldset>
    );
  }
  if (type === "array") {
    const list: any[] = Array.isArray(value) ? value : [];
    return (
      <fieldset>
        <legend>
          {label}
          {required ? " *" : ""}
        </legend>
        {schema.description && <small>{schema.description}</small>}
        {list.map((item, index) => (
          <div className="friendly-array-item" key={index}>
            <Fields
              value={item}
              onChange={(next) =>
                onChange(
                  list.map((old, position) =>
                    position === index ? next : old,
                  ),
                )
              }
              schema={schema.items || {}}
              label={`${label} · 第 ${index + 1} 项`}
            />
            <button
              className="btn"
              type="button"
              onClick={() =>
                onChange(list.filter((_, position) => position !== index))
              }
            >
              移除第 {index + 1} 项
            </button>
          </div>
        ))}
        <button
          className="btn"
          type="button"
          disabled={
            schema.maxItems !== undefined && list.length >= schema.maxItems
          }
          onClick={() => onChange([...list, formDefault(schema.items)])}
        >
          添加一项{label}
        </button>
      </fieldset>
    );
  }
  if (type === "boolean")
    return (
      <label className="friendly-check">
        <input
          type="checkbox"
          aria-label={label}
          checked={value === true}
          onChange={(event) => onChange(event.target.checked)}
        />
        {label}
        {schema.description && <small>{schema.description}</small>}
      </label>
    );
  const caption = `${label}${required ? " *" : ""}`;
  const optionalEmpty = !required && (value === undefined || value === "");
  const setInput = (text: string) =>
    onChange(
      !required && text === ""
        ? undefined
        : type === "integer" || type === "number"
          ? text === ""
            ? ""
            : Number(text)
          : text,
    );
  return (
    <label htmlFor={id}>
      {caption}
      {schema.enum ? (
        <select
          id={id}
          aria-label={caption}
          required={required}
          value={optionalEmpty ? "" : String(value ?? "")}
          onChange={(event) =>
            onChange(
              !required && event.target.value === ""
                ? undefined
                : schema.enum.find(
                    (option: any) => String(option) === event.target.value,
                  ),
            )
          }
        >
          <option value="">请选择{required ? "" : "（选填）"}</option>
          {schema.enum.map((option: any) => (
            <option key={String(option)} value={String(option)}>
              {fieldLabel(String(option))}
            </option>
          ))}
        </select>
      ) : type === "string" &&
        (schema.format === "textarea" ||
          [
            "内容",
            "文字内容",
            "处理要求",
            "原文摘录",
            "说明",
            "人工原文标注",
          ].includes(label)) ? (
        <textarea
          id={id}
          aria-label={caption}
          rows={3}
          required={required}
          value={value ?? ""}
          onChange={(event) => setInput(event.target.value)}
        />
      ) : (
        <input
          id={id}
          aria-label={caption}
          type={
            type === "integer" || type === "number"
              ? "number"
              : schema.format === "uri"
                ? "url"
                : "text"
          }
          step={type === "integer" ? 1 : type === "number" ? "any" : undefined}
          min={schema.minimum}
          max={schema.maximum}
          required={required}
          maxLength={schema.maxLength}
          value={value ?? ""}
          onChange={(event) => setInput(event.target.value)}
        />
      )}
      {schema.description && <small>{schema.description}</small>}
    </label>
  );
}

export const providerSchema = {
  type: "object",
  properties: {
    url: { type: "string", format: "uri" },
    access_model: { type: "string", enum: ["free_api", "metered_api"] },
    allowed_origins: {
      type: "array",
      items: { type: "string", format: "uri" },
      description: "填写服务实际使用的网址来源，例如 https://example.com。",
    },
    terms_ref: { type: "string" },
    currency: { type: "string", enum: ["CNY", "USD"] },
    price_per_call: {
      type: "string",
      description: "填写服务允许的单次费用上限，免费服务填 0。",
    },
    max_cost: { type: "string" },
    pricing_ref: { type: "string" },
    subscription_required: { type: "boolean" },
    allow_private: { type: "boolean" },
    include_sources: { type: "boolean" },
  },
};

export function localProviderSchema(identity: string) {
  const directoryMap = {
    type: "object",
    additionalProperties: { type: "string" },
    description: "添加一个便于识别的名称，并填写对应的本机绝对路径。",
  };
  const properties: Row = {
    approved_roots: directoryMap,
    repositories: directoryMap,
    url: { type: "string", format: "uri" },
    allowed_origins: providerSchema.properties.allowed_origins,
    allow_private: { type: "boolean" },
    connection_id: { type: "string" },
    folder_scope: { type: "string" },
    library_scope: { type: "string" },
    institution: { type: "string" },
    local_model: {
      type: "object",
      properties: {
        url: { type: "string", format: "uri" },
        model: { type: "string" },
      },
    },
    dataset_scope: { type: "string" },
    queries: { type: "object" },
    runs: { type: "object" },
    scenarios: { type: "object" },
    execution_enabled: { type: "boolean" },
    engine_path: { type: "string" },
    tex_image: { type: "string" },
    storage_scope: { type: "string" },
  };
  const fields: Record<string, string[]> = {
    M01: ["approved_roots"],
    M02: [
      "url",
      "connection_id",
      "folder_scope",
      "allowed_origins",
      "allow_private",
    ],
    M03: ["url", "allowed_origins", "allow_private"],
    M06: ["url", "allowed_origins"],
    M07: ["url", "allowed_origins", "institution"],
    M09: ["url", "allowed_origins"],
    M10: ["url", "allowed_origins"],
    M12: ["url", "allowed_origins"],
    M13: ["url", "library_scope", "allowed_origins", "allow_private"],
    M19: ["local_model"],
    M20: ["local_model"],
    M22: ["local_model"],
    M23: ["local_model"],
    M24: ["local_model"],
    M32: ["dataset_scope", "queries"],
    M34: ["execution_enabled"],
    M35: ["repositories"],
    M36: ["runs"],
    M37: ["scenarios", "allowed_origins"],
    M43: ["engine_path", "tex_image"],
    M44: ["url", "allowed_origins"],
    M45: ["url", "storage_scope", "allowed_origins"],
    M47: ["url", "storage_scope", "allowed_origins"],
  };
  return {
    type: "object",
    properties: Object.fromEntries(
      (fields[identity] || []).map((key) => [key, properties[key]]),
    ),
  };
}
