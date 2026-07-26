const DRAWING_FACT_LABELS: Record<string, string> = {
  drawing_number: "图号",
  revision: "版本",
  part_name: "零件名称",
  material: "材料",
  weight: "重量",
  declared_unit: "单位",
  general_tolerance: "一般公差",
  dimensional_tolerance: "尺寸公差",
  geometric_tolerance: "形位公差",
  unresolved_annotation: "待确认尺寸标注",
  surface_roughness: "表面粗糙度",
  thread: "螺纹",
  surface_treatment: "表面处理",
  heat_treatment: "热处理",
  inspection_requirement: "检验要求",
  technical_note: "技术要求",
};

const COMMON_TRANSLATIONS: Array<[RegExp, string]> = [
  [/Visible surfaces A\s*\(3D model violet\)/giu, "A 区可见表面（3D 模型紫色区域）"],
  [/sandblast\s*\(Sand type:\s*#?(\d+)\)/giu, "#$1 喷砂"],
  [/sandblast\s+Sand type:\s*#?(\d+)/giu, "#$1 喷砂"],
  [/Coating:\s*hard anodized,?\s*black/giu, "黑色硬质阳极氧化"],
  [/hard anodized,?\s*black/giu, "黑色硬质阳极氧化"],
  [/S\s*=\s*([\d.]+)\s*mm2/giu, "面积约 $1 mm²"],
  [/On the surfaces A contact spots are not allowed\.?/giu, "A 面不允许有接触痕迹"],
  [/Cover all M2[,.]5 threads before coating/giu, "涂层前遮蔽所有 M2.5 螺纹"],
  [/The not indicated limiting deviations:\s*H12;\s*h12;\s*IT12\/2\.?/giu, "未注极限偏差：孔 H12、轴 h12、其他 IT12/2"],
  [/(?:The )?sharp edges should be blunted\.?/giu, "锐边倒钝"],
  [/(?:The )?not indicated sizes to make accordingly volumetric model\.?/giu, "未注尺寸按 3D 模型加工"],
  [/Ocular Lens Casing/giu, "目镜外壳"],
  [/6061 Alloy/giu, "6061 铝合金"],
];

function compactSpaces(value: string): string {
  return value
    .replace(/\r?\n+/gu, " ")
    .replace(/\s+/gu, " ")
    .replace(/\s+([，。；：、])/gu, "$1")
    .trim();
}

function translateCommon(value: string): string {
  let result = value
    .replace(/^\s*(?:surface treatment|technical note)\s*:\s*/iu, "")
    .replace(/(?<=\d),(?=\d)/gu, ".")
    .replace(/(?<=[\dM])x(?=\d)/giu, "×");
  for (const [pattern, replacement] of COMMON_TRANSLATIONS) {
    result = result.replace(pattern, replacement);
  }
  return compactSpaces(result);
}

function unique(values: string[]): string[] {
  const seen = new Set<string>();
  return values.filter((value) => {
    const key = value.toLocaleLowerCase("zh-CN").replace(/[\s，。；：、/()（）]/gu, "");
    if (!key || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function summarizeDimensionClusters(value: string): string | null {
  if (!/dimension text cluster/iu.test(value)) return null;
  const clusters = value.split(/\s*\/\s*(?=dimension text cluster)/iu);
  const dimensions = clusters.flatMap((cluster) => {
    const nominal = cluster.match(/\bnominal\s+(-?[\d.]+)/iu)?.[1];
    if (!nominal) return [];
    const sign = cluster.match(/\bsign\s+([+-])/iu)?.[1] ?? "";
    const deviation = cluster.match(/\bdeviation\s+([\d.]+)/iu)?.[1];
    const adjacent = cluster.match(/\badjacent\s+([\d.]+)/iu)?.[1];
    if (deviation) return [`${nominal}（${sign}${deviation}）`];
    if (adjacent) return [`${nominal}（邻近标注 ${adjacent}，需核对）`];
    return [`${nominal}（公差需核对）`];
  });
  if (!dimensions.length) return "存在无法自动配对的尺寸与公差标注，需对照图纸确认。";
  const visible = dimensions.slice(0, 10);
  return `尺寸标注：${visible.join("、")}${dimensions.length > visible.length ? `等 ${dimensions.length} 处` : ""}`;
}

function summarizeThread(value: string): string {
  const parts = unique(translateCommon(value).split(/\s+\/\s+/gu).map((item) => item.trim()));
  return parts.map((part) => {
    const match = part.match(/^((?:\d+×)?M\d+(?:\.\d+)?)(?:×([\d.]+))?(?:\((P[\d.]+)\))?-(6[HhGg])(?:\/([\d.]+×45°))?$/u);
    if (!match) return part;
    const [, thread, pitchOrLead, parenthesizedPitch, tolerance, chamfer] = match;
    const threadSize = parenthesizedPitch && pitchOrLead
      ? `${thread}，导程 ${pitchOrLead}；螺距 ${parenthesizedPitch.slice(1)}`
      : `${thread}${pitchOrLead ? `，螺距 ${pitchOrLead}` : ""}`;
    return [
      threadSize,
      `公差 ${tolerance}`,
      chamfer ? `倒角 ${chamfer}` : "",
    ].filter(Boolean).join("；");
  }).join("；");
}

function summarizeStatements(value: string): string {
  const statements = unique(
    translateCommon(value)
      .split(/\s+\/\s+|\s*\.\s+(?=\d+\.)/gu)
      .map((item) => item.replace(/^\d+[.)]\s*/u, "").trim())
      .filter(Boolean),
  );
  const visible = statements.slice(0, 8);
  return `${visible.join("；")}${statements.length > visible.length ? `；另有 ${statements.length - visible.length} 项要求` : ""}`;
}

export function drawingFactLabel(kind: string): string {
  return DRAWING_FACT_LABELS[kind] ?? "其他图纸信息";
}

export function readableDrawingValue(kind: string, rawValue: string): string {
  const dimensionSummary = summarizeDimensionClusters(rawValue);
  if (dimensionSummary) return dimensionSummary;
  if (kind === "thread") return summarizeThread(rawValue);
  if (kind === "technical_note" || kind === "surface_treatment") return summarizeStatements(rawValue);
  return translateCommon(rawValue);
}

export function readableDrawingValues(kind: string, rawValues: string[]): string[] {
  return unique(rawValues.map((value) => readableDrawingValue(kind, value)).filter(Boolean));
}
