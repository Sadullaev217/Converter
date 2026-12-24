"use strict";

const fs = require("fs");
const {
  Document,
  Packer,
  Paragraph,
  TextRun,
  ImageRun,
  Table,
  TableRow,
  TableCell,
  HeadingLevel,
  WidthType,
  ShadingType,
  BorderStyle,
  LevelFormat,
  AlignmentType,
  LineRuleType,
  Header,
  Footer,
  PageNumber,
  Tab,
  TabStopType,
} = require("docx");
const { getPngSize } = require("./pngSize");

// US Letter with 1" margins, in points. Used when the PDF's own page is unknown.
const DEFAULT_PAGE = { width: 612, height: 792, left: 72, right: 72, top: 72, bottom: 72 };
const PX_PER_PT = 96 / 72;
const ALIGNMENTS = { left: AlignmentType.LEFT, center: AlignmentType.CENTER, right: AlignmentType.RIGHT };

const HEADING_LEVELS = {
  1: HeadingLevel.HEADING_1,
  2: HeadingLevel.HEADING_2,
  3: HeadingLevel.HEADING_3,
};

const CALLOUT_STYLES = {
  warning: { fill: "FDECEA", border: "D93025" },
  important: { fill: "FFF4E5", border: "F29900" },
  tip: { fill: "E8F0FE", border: "1A73E8" },
  note: { fill: "E6F4EA", border: "137333" },
  screenshot: { fill: "F1F3F4", border: "5F6368" },
};

const PAGE_COLOR = "FFFFFF";
const TABLE_HEADER_FILL = "D9E2F3";
const MIN_CONTRAST = 2.5;
const TABLE_BORDER = { style: BorderStyle.SINGLE, size: 4, color: "BFBFBF" };
const TABLE_BORDERS = Object.fromEntries(
  ["top", "bottom", "left", "right", "insideHorizontal", "insideVertical"].map((side) => [side, TABLE_BORDER]),
);

const halfPoints = (pt) => Math.round(pt * 2);
const twips = (pt) => Math.round(pt * 20);

function luminance(hex) {
  const [r, g, b] = [0, 2, 4]
    .map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** The colour, unless it would be unreadable: the PDF may have had a dark background that isn't reproduced. */
function readableColor(color, background = PAGE_COLOR) {
  if (!color) return undefined;
  const [light, dark] = [luminance(color), luminance(background)].sort((a, b) => b - a);
  return (light + 0.05) / (dark + 0.05) >= MIN_CONTRAST ? color : undefined;
}

/** Run properties for a PDF style. With `base`, only what differs from it, so text keeps following its Word style. */
function runProps(style, base, background) {
  if (!style) return {};
  const full = {
    font: style.family || undefined,
    size: halfPoints(style.size),
    color: readableColor(style.color, background),
    bold: Boolean(style.bold),
    italics: Boolean(style.italic),
  };
  const inherited = base ? runProps(base) : {};
  return Object.fromEntries(Object.entries(full).filter(([key, value]) => value !== undefined && value !== inherited[key]));
}

const runningStyleId = (edge, index) => `Pdf${edge === "header" ? "Header" : "Footer"}${index + 1}`;

/** A Word style per header and footer line. Page numbers take their look from it. */
function runningStyles(running, base) {
  return ["header", "footer"].flatMap((edge) =>
    running[edge].map((line, i) => ({
      id: runningStyleId(edge, i),
      name: `PDF ${edge} ${i + 1}`,
      basedOn: "Normal",
      run: runProps(line.style, base),
    })),
  );
}

function themeStyles(theme) {
  if (!theme) return {};
  const styles = { document: { run: runProps(theme.body) } };
  for (const [level, style] of Object.entries(theme.headings)) styles[`heading${level}`] = { run: runProps(style) };
  return { default: styles };
}

const NUMBERED_LIST_REFERENCE_PREFIX = "pdf-to-docx-numbered-list-";

function numberedListReference(listId) {
  return `${NUMBERED_LIST_REFERENCE_PREFIX}${listId || 0}`;
}

const DEFAULT_MARKER = "•";

function bulletReference(marker = DEFAULT_MARKER) {
  return `pdf-to-docx-bullet-${marker.codePointAt(0)}`;
}

function buildBulletLevels(marker) {
  return [0, 1, 2, 3].map((level) => ({
    level,
    format: LevelFormat.BULLET,
    text: marker,
    alignment: AlignmentType.START,
    style: { paragraph: { indent: { left: 720 * (level + 1), hanging: 360 } } },
  }));
}

function buildNumberingLevels() {
  return [0, 1, 2, 3].map((level) => ({
    level,
    format: LevelFormat.DECIMAL,
    text: `%${level + 1}.`,
    alignment: AlignmentType.START,
    style: {
      paragraph: {
        indent: { left: 720 * (level + 1), hanging: 360 },
      },
    },
  }));
}

/** `theme` and `layout` come from parseDocument(); without them Word's defaults are used. */
function buildDocument(nodes, theme, layout) {
  const page = layout || DEFAULT_PAGE;
  const ctx = { ...(theme || { body: null, headings: {} }), contentWidth: page.width - page.left - page.right };
  const children = nodes.flatMap((node) => renderNode(node, ctx));

  // Each distinct numbered-list block in the source PDF gets its own
  // numbering instance so unrelated lists each restart at "1." instead of
  // all counting up together (docx/Word continues numbering by default
  // whenever paragraphs share the same numbering reference).
  const listIds = new Set([0]);
  nodes.forEach((node) => {
    if (node.type === "numbered") listIds.add(node.listId || 0);
  });

  const markers = new Set(nodes.filter((n) => n.type === "bullet").map((n) => n.marker || DEFAULT_MARKER));

  return new Document({
    styles: { ...themeStyles(theme), paragraphStyles: page.running ? runningStyles(page.running, ctx.body) : [] },
    numbering: {
      config: [
        ...Array.from(listIds).map((listId) => ({
          reference: numberedListReference(listId),
          levels: buildNumberingLevels(),
        })),
        ...Array.from(markers).map((marker) => ({ reference: bulletReference(marker), levels: buildBulletLevels(marker) })),
      ],
    },
    sections: [
      {
        ...sectionProps(page, ctx),
        children,
      },
    ],
  });

}

/** Page setup plus the running header and footer. */
function sectionProps(page, ctx) {
  const running = page.running || { header: [], footer: [] };
  const margin = Object.fromEntries(["top", "bottom", "left", "right"].map((side) => [side, twips(page[side])]));
  if (running.headerDistance !== undefined) margin.header = twips(running.headerDistance);
  if (running.footerDistance !== undefined) margin.footer = twips(running.footerDistance);

  const build = (Type, edge) => {
    const lines = running[edge];
    const paragraph = (line) => runningParagraph(line, runningStyleId(edge, lines.indexOf(line)), ctx);
    const every = lines.map(paragraph);
    const first = lines.filter((line) => line.onFirstPage).map(paragraph);
    return {
      default: every.length ? new Type({ children: every }) : undefined,
      first: running.differentFirstPage && first.length ? new Type({ children: first }) : undefined,
    };
  };
  return {
    properties: {
      titlePage: running.differentFirstPage || undefined,
      page: {
        size: { width: twips(page.width), height: twips(page.height) },
        margin,
        pageNumbers: running.firstNumber !== undefined && running.firstNumber !== 1 ? { start: running.firstNumber } : undefined,
      },
    },
    headers: build(Header, "header"),
    footers: build(Footer, "footer"),
  };
}

/** One header or footer line. Text on both sides is set apart with tab stops. */
function runningParagraph({ parts }, styleId, ctx) {
  const FIELDS = { page: PageNumber.CURRENT, pages: PageNumber.TOTAL_PAGES };
  const toRun = (child) => new TextRun({ children: [child] });
  const content = (part) => part.fields.map((f) => toRun(typeof f === "string" ? f : FIELDS[f.field]));
  if (parts.length === 1) {
    return new Paragraph({ style: styleId, alignment: ALIGNMENTS[parts[0].align], children: content(parts[0]) });
  }
  const tabStops = [];
  const children = [];
  for (const part of parts) {
    if (part.align !== "left") {
      const center = part.align === "center";
      tabStops.push({
        type: center ? TabStopType.CENTER : TabStopType.RIGHT,
        position: twips(center ? ctx.contentWidth / 2 : ctx.contentWidth),
      });
      children.push(toRun(new Tab()));
    } else if (children.length) {
      children.push(toRun(" "));
    }
    children.push(...content(part));
  }
  return new Paragraph({ style: styleId, tabStops, children });
}

async function buildDocx(nodes, outputPath, theme, layout) {
  const buffer = await Packer.toBuffer(buildDocument(nodes, theme, layout));
  fs.writeFileSync(outputPath, buffer);
}

function textRun(node, base) {
  return new TextRun({ text: node.text, ...runProps(node.style, base) });
}

/** "At least" keeps the PDF's line spacing without cutting off larger text added later. */
function lineSpacing(node) {
  return node.linePitch ? { line: twips(node.linePitch), lineRule: LineRuleType.AT_LEAST } : {};
}

function outerSpacing(node) {
  const spacing = {};
  if (node.spaceBefore !== undefined) spacing.before = twips(node.spaceBefore);
  if (node.spaceAfter !== undefined) spacing.after = twips(node.spaceAfter);
  return spacing;
}

/** Alignment, spacing and indent of a text node. */
function layoutProps(node) {
  return {
    alignment: node.align === "center" ? AlignmentType.CENTER : undefined,
    spacing: { ...outerSpacing(node), ...lineSpacing(node) },
    indent: node.indent && { left: twips(node.indent.left), hanging: twips(node.indent.hanging) },
  };
}

function renderNode(node, theme) {
  switch (node.type) {
    case "heading":
      return [
        new Paragraph({
          heading: HEADING_LEVELS[node.level] || HeadingLevel.HEADING_3,
          pageBreakBefore: Boolean(node.pageBreakBefore),
          ...layoutProps(node),
          children: [textRun(node, theme.headings[node.level])],
        }),
      ];

    case "paragraph":
      return [new Paragraph({ ...layoutProps(node), children: [textRun(node, theme.body)] })];

    case "bullet":
      return [
        new Paragraph({
          numbering: { reference: bulletReference(node.marker), level: node.level || 0 },
          ...layoutProps(node),
          children: [textRun(node, theme.body)],
        }),
      ];

    case "numbered":
      return [
        new Paragraph({
          numbering: { reference: numberedListReference(node.listId), level: node.level || 0 },
          ...layoutProps(node),
          children: [textRun(node, theme.body)],
        }),
      ];

    case "table":
      return [buildTable(node, theme)];

    case "code":
      return buildCodeBlock(node);

    case "callout":
      return [buildCallout(node, theme)];

    case "image":
      return buildImage(node, theme);

    default:
      return [];
  }
}

function distributeWidths(total, count) {
  const base = Math.floor(total / count);
  const remainder = total - base * count;
  return Array.from({ length: count }, (_, i) => base + (i < remainder ? 1 : 0));
}

function buildTable(node, theme) {
  const headerRun = { bold: true, ...runProps(node.headerStyle, theme.body, TABLE_HEADER_FILL) };
  const cellRun = runProps(node.style, theme.body);
  const colCount = node.rows[0].length;
  const widths = node.columnWidths ? node.columnWidths.map(twips) : distributeWidths(twips(theme.contentWidth), colCount);
  const tableWidth = widths.reduce((a, b) => a + b, 0);
  const padding = node.cellPadding && { x: twips(node.cellPadding.x), y: twips(node.cellPadding.y) };

  const rows = node.rows.map(
    (cells, rowIdx) =>
      new TableRow({
        tableHeader: rowIdx === 0,
        children: cells.map(
          (cellText, colIdx) =>
            new TableCell({
              width: { size: widths[colIdx], type: WidthType.DXA },
              shading:
                rowIdx === 0
                  ? { type: ShadingType.CLEAR, fill: TABLE_HEADER_FILL, color: "auto" }
                  : undefined,
              children: [
                new Paragraph({
                  spacing: lineSpacing(node),
                  children: [new TextRun({ text: cellText, ...(rowIdx === 0 ? headerRun : cellRun) })],
                }),
              ],
            }),
        ),
      }),
  );

  return new Table({
    width: { size: tableWidth, type: WidthType.DXA },
    indent: node.indent ? { size: twips(node.indent), type: WidthType.DXA } : undefined,
    margins: padding && {
      marginUnitType: WidthType.DXA,
      top: padding.y,
      bottom: padding.y,
      left: padding.x,
      right: padding.x,
    },
    columnWidths: widths,
    borders: TABLE_BORDERS,
    rows,
  });
}

function buildCodeBlock(node) {
  const border = { style: BorderStyle.SINGLE, size: 4, color: "999999" };
  const lines = node.lines.length ? node.lines : [""];
  const run = { font: "Consolas", size: 20, ...runProps(node.style) };
  return lines.map(
    (line, i) =>
      new Paragraph({
        shading: { type: ShadingType.CLEAR, fill: "F2F2F2", color: "auto" },
        border: {
          top: i === 0 ? border : undefined,
          bottom: i === lines.length - 1 ? border : undefined,
          left: border,
          right: border,
        },
        spacing: {
          before: i === 0 ? twips(node.spaceBefore || 0) : 0,
          after: i === lines.length - 1 ? twips(node.spaceAfter || 0) : 0,
          ...lineSpacing(node),
        },
        children: [new TextRun({ text: line.length ? line : " ", ...run })],
      }),
  );
}

function buildCallout(node, { contentWidth }) {
  const width = twips(contentWidth);
  const style = CALLOUT_STYLES[node.kind] || CALLOUT_STYLES.note;
  const border = { style: BorderStyle.SINGLE, size: 6, color: style.border };
  return new Table({
    width: { size: width, type: WidthType.DXA },
    columnWidths: [width],
    rows: [
      new TableRow({
        children: [
          new TableCell({
            width: { size: width, type: WidthType.DXA },
            shading: { type: ShadingType.CLEAR, fill: style.fill, color: "auto" },
            borders: { top: border, bottom: border, left: border, right: border },
            children: [
              new Paragraph({
                children: [
                  new TextRun({ text: `${node.label}: `, bold: true }),
                  new TextRun(node.text),
                ],
              }),
            ],
          }),
        ],
      }),
    ],
  });
}

function buildImage(node, { contentWidth }) {
  try {
    const data = fs.readFileSync(node.file);
    const { width, height } = getPngSize(data);
    if (!width || !height) return [];

    // The size it had on the PDF page, or its own size, scaled down to fit.
    const shown = node.width && node.height ? { width: node.width * PX_PER_PT, height: node.height * PX_PER_PT } : { width, height };
    const scale = Math.min(1, (contentWidth * PX_PER_PT) / shown.width);
    const targetWidth = Math.round(shown.width * scale);
    const targetHeight = Math.round(shown.height * scale);

    return [
      new Paragraph({
        alignment: ALIGNMENTS[node.align || "center"],
        spacing: outerSpacing(node),
        children: [
          new ImageRun({
            type: "png",
            data,
            transformation: { width: targetWidth, height: targetHeight },
          }),
        ],
      }),
    ];
  } catch (err) {
    console.warn(`Skipping image ${node.file}: ${err.message}`);
    return [];
  }
}

module.exports = { buildDocx, buildDocument, readableColor };
