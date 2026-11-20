import { useLoad } from "../core/useResource";
import { Button, Modal, Field } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, formValues } from "../core/presentation";
import { useState } from "react";
import { FlaskConical } from "lucide-react";
import { apiUrl, send } from "../client";

export default function ChartTools() {
  const { pid, tick, act } = useApp();
  const { data: files } = useLoad("/projects/" + pid + "/files", tick);
  const [open, setOpen] = useState(false);
  const [savedChart, setSavedChart] = useState<Row | null>(null);
  const [chartKind, setChartKind] = useState("histogram");
  return (
    <>
      <Button onClick={() => setOpen(true)}>
        <FlaskConical size={15} />
        从真实数据绘图
      </Button>
      {open && (
        <Modal title="从数据生成论文图表" onClose={() => setOpen(false)}>
          <form
            onSubmit={async (e) => {
              const values = formValues(e);
              const { width_mm, unit, bins, row_start, row_end, ...chart } = values;
              const range = Object.fromEntries(Object.entries({ bins, row_start, row_end }).filter(([, value]) => value !== "" && value != null).map(([key, value]) => [key, Number(value)]));
              const d = await act(
                () => send("/projects/" + pid + "/charts", { ...chart, ...range, delivery_spec: { width_mm: Number(width_mm), unit } }),
                "图表已保存到研究产物，可在编辑器插入",
              );
              if (d) setSavedChart(d);
            }}
          >
            <Field label="数据文件">
              <select name="file_id" required>
                {files
                  ?.filter((f: Row) => [".csv", ".xlsx"].includes(f.extension))
                  .map((f: Row) => (
                    <option key={f.id} value={f.id}>
                      {f.name}
                    </option>
                  ))}
              </select>
            </Field>
            <Field label="数值列名">
              <input name="column" required placeholder="与原始数据表头一致" />
            </Field>
            <Field label="图表类型"><select name="kind" value={chartKind} onChange={e => setChartKind(e.target.value)}><option value="histogram">直方图</option><option value="line">折线图</option><option value="scatter">散点图</option><option value="bar">柱状图</option></select></Field>
            {chartKind !== "histogram" && <Field label="横轴列（折线和散点为数值，柱状图可用类别）"><input name="x_column" required={["line", "scatter"].includes(chartKind)} placeholder="与原始数据表头一致" /></Field>}
            <Field label="分组列（可选）"><input name="group_column" /></Field>
            <Field label="XLSX 工作表名（留空使用首张）"><input name="sheet_name" /></Field>
            <Field label="起始数据行（从1开始，不含表头）"><input name="row_start" type="number" min={1} /></Field>
            <Field label="结束数据行（包含该行，留空至末行）"><input name="row_end" type="number" min={1} /></Field>
            {chartKind === "histogram" ? <Field label="分箱数（各组共用边界）"><input name="bins" type="number" min={1} max={200} /></Field> : <>
              <Field label="实际区间下界列（可选）"><input name="lower_column" /></Field>
              <Field label="实际区间上界列（可选）"><input name="upper_column" /></Field>
              <Field label="区间含义和计算方法"><input name="interval_description" placeholder="填写数据中区间的真实含义" /></Field>
            </>}
            <Field label="纵轴单位"><input name="unit" maxLength={100} /></Field>
            <Field label="目标宽度（毫米）"><input name="width_mm" type="number" min={30} max={500} defaultValue={150} required /></Field>
            <Field label="图表标题">
              <input name="title" placeholder="不填写则使用列名" />
            </Field>
            <Button type="submit" variant="primary">
              实际计算并绘图
            </Button>
            {savedChart && <div><p>{["png", "svg", "pdf", "source"].map(format => <a className="btn" key={format} href={apiUrl(`/projects/${pid}/charts/${savedChart.id}/download?format=${format}`)} download>下载 {format === "source" ? "复算数据与绘图记录" : format.toUpperCase()}</a>)}</p><Button type="button" onClick={async () => { const result = await act(() => send(`/projects/${pid}/charts/${savedChart.id}/reproduce`, {}), "已从冻结数值重新生成图表"); if (result) setSavedChart(result); }}>按冻结数据重新生成</Button><p>保留选中数据行、排除原因和实际区间；重复类别不会自动聚合。</p></div>}
          </form>
        </Modal>
      )}
    </>
  );
}
