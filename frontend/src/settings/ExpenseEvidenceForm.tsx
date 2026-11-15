import { useEffect, useState } from "react";
import { api } from "../client";

type Row = Record<string, any>;
const localTime = () => {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);
};

export default function ExpenseEvidenceForm({
  kind,
  profile = "primary",
  run,
  pending,
  onSave,
}: {
  kind: "tariff" | "receipt";
  profile?: string;
  run?: Row;
  pending: boolean;
  onSave: (file: File) => Promise<void>;
}) {
  const [fields, setFields] = useState<Row>({
    base_url: run?.base_url || "",
    model: run?.model || "",
    currency: run?.currency || "USD",
    source_url: "",
    amount: "",
    receipt_id: "",
    request_id: run?.provider_request_id || run?.remote_id || "",
    input_price: "",
    output_price: "",
    image_price: "",
  });
  const [date, setDate] = useState(localTime);
  const [error, setError] = useState("");
  const image = profile === "image-generation";
  useEffect(() => {
    if (kind !== "tariff") return;
    let alive = true;
    const path =
      profile === "primary"
        ? "/settings"
        : profile === "material-summary"
          ? "/material-summary/settings"
          : `/${profile}/settings`;
    api(path)
      .then((value) => {
        if (alive) {
          const config = value.provider || value;
          setFields((previous) => ({
            ...previous,
            base_url: config.base_url || "",
            model: config.model || "",
            currency: config.currency || "USD",
          }));
        }
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [kind, profile]);
  const field = (
    key: string,
    label: string,
    type = "text",
    optional = false,
  ) => (
    <label key={key}>
      {label}
      {optional ? "（选填）" : ""}
      <input
        type={type}
        required={!optional}
        min={type === "number" ? 0 : undefined}
        step={type === "number" ? "any" : undefined}
        value={fields[key] ?? ""}
        onChange={(event) =>
          setFields({ ...fields, [key]: event.target.value })
        }
      />
    </label>
  );
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        setError("");
        const timestamp = new Date(date);
        if (!Number.isFinite(timestamp.getTime()) || timestamp > new Date()) {
          setError("请选择有效的时间，且不能晚于现在。");
          return;
        }
        const document: Row = {
          base_url: fields.base_url.trim(),
          model: fields.model.trim(),
          currency: fields.currency,
          source_url: fields.source_url.trim(),
        };
        if (kind === "tariff")
          Object.assign(document, {
            captured_at: timestamp.toISOString(),
            unit: image ? "per_image" : "per_million_tokens",
            ...(image
              ? { image_price: Number(fields.image_price) }
              : {
                  input_price: Number(fields.input_price),
                  output_price: Number(fields.output_price),
                }),
          });
        else
          Object.assign(document, {
            receipt_id: fields.receipt_id.trim(),
            request_id: fields.request_id.trim(),
            ...(fields.client_request_id?.trim()
              ? { client_request_id: fields.client_request_id.trim() }
              : {}),
            amount: Number(fields.amount),
            billed_at: timestamp.toISOString(),
          });
        void onSave(
          new File(
            [JSON.stringify(document)],
            kind === "tariff" ? "quotation.json" : "receipt.json",
            { type: "application/json" },
          ),
        );
      }}
    >
      <fieldset className="settings-fieldset" disabled={pending}>
        <legend>
          {kind === "tariff" ? "登记服务商报价" : "登记本次调用账单"}
        </legend>
        <p className="muted">
          {kind === "tariff"
            ? "核对服务商公布的单价与币种。报价用于预算估算，实际支出以账单为准。"
            : "按服务商账单填写实际金额和请求编号，系统会核对对应的调用记录。"}
        </p>
        <div className="form-grid">
          {field("base_url", "接口地址", "url")}
          {field("model", "模型名称")}
          <label>
            币种
            <select
              value={fields.currency}
              onChange={(event) =>
                setFields({ ...fields, currency: event.target.value })
              }
            >
              <option value="USD">美元 USD</option>
              <option value="CNY">人民币 CNY</option>
            </select>
          </label>
          {field("source_url", "报价或账单来源网址", "url")}
          <label>
            {kind === "tariff" ? "报价获取时间" : "实际计费时间"}
            <input
              type="datetime-local"
              required
              value={date}
              onChange={(event) => setDate(event.target.value)}
            />
          </label>
          {kind === "tariff" ? (
            image ? (
              field("image_price", "每张图片单价", "number")
            ) : (
              <>
                {field("input_price", "每百万输入用量单价", "number")}
                {field("output_price", "每百万输出用量单价", "number")}
              </>
            )
          ) : (
            <>
              {field("amount", "本次实际金额", "number")}
              {field("receipt_id", "服务商凭证编号")}
              {field("request_id", "服务商请求编号")}
              {field(
                "client_request_id",
                "服务商回传的本机请求编号",
                "text",
                true,
              )}
            </>
          )}
        </div>
        {error && <p role="alert">{error}</p>}
        <button className="btn primary" type="submit">
          {pending
            ? "正在保存…"
            : kind === "tariff"
              ? "保存报价依据"
              : "保存并核对账单"}
        </button>
      </fieldset>
    </form>
  );
}
