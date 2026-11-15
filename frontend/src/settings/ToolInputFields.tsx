import { TextFields, formDefault } from "./SettingsFields";
type Row = Record<string, any>;
function requestsFor(result: Row): Record<string, Row> {
  const pending = result.result?.input_request || {};
  return {
    ...(pending.inputRequests || pending.input_requests || {}),
    ...Object.fromEntries(
      (result.legacy_inputs || []).map((item: Row) => [
        item.id,
        { params: item.request },
      ]),
    ),
  };
}
export function toolInputAnswers(result: Row, value: string) {
  const answers = JSON.parse(value).input_responses || {};
  return {
    input_responses: Object.fromEntries(
      Object.entries(requestsFor(result)).map(([key, request]) => {
        const params = request.params || {};
        const answer = answers[key] || { action: "accept" };
        return [
          key,
          {
            action: answer.action,
            ...(answer.action === "accept" && params.mode !== "url"
              ? {
                  content:
                    answer.content ||
                    formDefault(
                      params.requestedSchema ||
                        params.requested_schema || { type: "object" },
                    ),
                }
              : {}),
          },
        ];
      }),
    ),
  };
}
export default function ToolInputFields({
  result,
  value,
  onChange,
  disabled,
}: {
  result: Row;
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
}) {
  const responses = toolInputAnswers(result, value).input_responses;
  function update(key: string, answer: Row) {
    onChange(
      JSON.stringify({ input_responses: { ...responses, [key]: answer } }),
    );
  }
  return (
    <div>
      {Object.entries(requestsFor(result)).map(([key, request], index) => {
        const params = request.params || {},
          answer = responses[key];
        return (
          <fieldset className="settings-fieldset" key={key} disabled={disabled}>
            <legend>补充信息 {index + 1}</legend>
            <p>{params.message || "请确认是否提供以下信息。"}</p>
            <label>
              处理方式
              <select
                value={answer.action}
                onChange={(event) =>
                  update(key, {
                    action: event.target.value,
                    ...(event.target.value === "accept" && params.mode !== "url"
                      ? {
                          content: formDefault(
                            params.requestedSchema ||
                              params.requested_schema || { type: "object" },
                          ),
                        }
                      : {}),
                  })
                }
              >
                <option value="accept">确认提供</option>
                <option value="decline">拒绝提供</option>
                <option value="cancel">取消这次补充</option>
              </select>
            </label>
            {answer.action === "accept" &&
              (params.mode === "url" ? (
                typeof params.url === "string" &&
                /^https?:\/\//i.test(params.url) && (
                  <a
                    className="btn"
                    href={params.url}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    打开服务确认页面
                  </a>
                )
              ) : (
                <TextFields
                  label="需要补充的内容"
                  value={JSON.stringify(answer.content || {})}
                  onChange={(text) =>
                    update(key, { action: "accept", content: JSON.parse(text) })
                  }
                  schema={
                    params.requestedSchema ||
                    params.requested_schema || { type: "object" }
                  }
                />
              ))}
          </fieldset>
        );
      })}
    </div>
  );
}
