import { useLoad } from "../core/useResource";
import { Button, Modal, Field } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, money } from "../core/presentation";
import { useState } from "react";
import { Save, Wallet } from "lucide-react";
import { send } from "../client";

export function BudgetDialog({
  pid,
  data,
  onClose,
}: {
  pid: string;
  data: Row | null;
  onClose: () => void;
}) {
  const { act } = useApp();
  const limit = Number(data?.limit ?? 0);
  const used = Number(data?.used ?? 0);
  const available = Number(data?.available ?? 0);
  const currency = String(data?.currency ?? "USD");
  const [value, setValue] = useState(String(limit));
  const [busy, setBusy] = useState(false);
  const amount = Number(value);
  const valid = Number.isFinite(amount) && amount >= 0;
  const unchanged = Math.abs(amount - limit) < 1e-9;
  const add = (step: number) =>
    setValue(String(Math.round((limit + step) * 1e6) / 1e6));
  const save = async () => {
    if (!valid || busy) return;
    setBusy(true);
    try {
      const d = await act(
        () => send("/projects/" + pid, { budget: amount }, "PATCH"),
        `项目预算已更新为 ${money(amount)} ${currency}`,
      );
      if (d) onClose();
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title="项目预算" onClose={onClose}>
      <div className="budget-summary">
        <div>
          <span>项目总预算</span>
          <strong>
            {money(limit)} {currency}
          </strong>
        </div>
        <div>
          <span>已占用</span>
          <strong>
            {money(used)} {currency}
          </strong>
        </div>
        <div className={available <= 0 ? "alert" : ""}>
          <span>可用</span>
          <strong>
            {money(available)} {currency}
          </strong>
        </div>
      </div>
      <p className="muted">
        可用 = 项目总预算 − 已占用。已占用计入已完成、无效完成和手动结算的费用；发送前失败与被拒绝的请求不计入。写作、规则整理等任务的本次预算不能超过「可用」。
      </p>
      {Number(data?.unknown_reserved ?? 0) > 0 && (
        <p className="muted">
          另有待核实预留 {money(data?.unknown_reserved)} {currency}
          {Number(data?.unresolved_calls ?? 0) > 0
            ? `，来自 ${data?.unresolved_calls} 次结果未知的调用`
            : ""}
          。可在「费用依据」中核对服务商账单后释放。
        </p>
      )}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <Field
          label={`新的项目总预算（${currency}）`}
          hint="只是本机控制的上限，不会向服务商充值；填小数也可以。"
        >
          <input
            autoFocus
            type="number"
            min="0"
            step="0.01"
            aria-label="新的项目总预算"
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
        </Field>
        <div className="actions mb">
          {[5, 10, 20].map((step) => (
            <Button key={step} onClick={() => add(step)}>
              +{step}
            </Button>
          ))}
          <Button onClick={() => setValue(String(Math.round((used + 10) * 1e6) / 1e6))}>
            已占用 +10
          </Button>
        </div>
        {valid && amount < used && (
          <p className="budget-warn" role="alert">
            低于已占用 {money(used)} {currency}
            ，保存后可用额度会变成 0，写作等任务将无法发起。
          </p>
        )}
        {!valid && (
          <p className="budget-warn" role="alert">
            请填写不小于 0 的金额。
          </p>
        )}
        <div className="actions">
          <Button variant="primary" type="submit" disabled={!valid || busy || unchanged}>
            <Save size={15} />
            {busy ? "保存中…" : "保存预算"}
          </Button>
          <Button onClick={onClose}>取消</Button>
        </div>
      </form>
    </Modal>
  );
}

export default function BudgetEntry() {
  const { pid, tick } = useApp();
  const [open, setOpen] = useState(false);
  const { data } = useLoad(pid ? "/projects/" + pid + "/expense-budget" : null, tick);
  if (!pid) return null;
  const available = Number(data?.available ?? 0);
  const limit = Number(data?.limit ?? 0);
  const currency = String(data?.currency ?? "USD");
  const low = !!data && available <= Math.max(2, limit * 0.1);
  return (
    <>
      <button
        className={`budget-trigger${low ? " low" : ""}`}
        aria-label="项目预算"
        title={`项目预算 ${money(limit)} ${currency}，可用 ${money(available)} ${currency}`}
        onClick={() => setOpen(true)}
      >
        <Wallet size={16} />
        <span>预算</span>
        <strong>
          {money(available)} / {money(limit)} {currency}
        </strong>
      </button>
      {open && <BudgetDialog pid={pid} data={data} onClose={() => setOpen(false)} />}
    </>
  );
}
