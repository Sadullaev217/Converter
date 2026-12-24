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
} = require("docx");
const { getPngSize } = require("./pngSize");

// US Letter, 1" margins, in twentieths-of-a-point (DXA).
const PAGE_WIDTH_DXA = 12240;
const MARGIN_DXA = 1440;
const CONTENT_WIDTH_DXA = PAGE_WIDTH_DXA - MARGIN_DXA * 2; // 9360
const CONTENT_WIDTH_PX = Math.round((CONTENT_WIDTH_DXA * 96) / 1440); // 624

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

function themeStyles(theme) {
  if (!theme) return undefined;
  const styles = { document: { run: runProps(theme.body) } };
  for (const [level, style] of Object.entries(theme.headings)) styles[`heading${level}`] = { run: runProps(style) };
  return { default: styles };
}

const NUMBERED_LIST_REFERENCE_PREFIX = "pdf-to-docx-numbered-list-";

function numberedListReference(listId) {
  return `${NUMBERED_LIST_REFERENCE_PREFIX}${listId || 0}`;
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

/** `theme` comes from parseDocument(); null keeps Word's own default styles. */
function buildDocument(nodes, theme) {
  const children = nodes.flatMap((node) => renderNode(node, theme || { body: null, headings: {} }));

  // Each distinct numbered-list block in the source PDF gets its own
  // numbering instance so unrelated lists each restart at "1." instead of
  // all counting up together (docx/Word continues numbering by default
  // whenever paragraphs share the same numbering reference).
  const listIds = new Set([0]);
  nodes.forEach((node) => {
    if (node.type === "numbered") listIds.add(node.listId || 0);
  });

  return new Document({
    styles: themeStyles(theme),
    numbering: {
      config: Array.from(listIds).map((listId) => ({
        reference: numberedListReference(listId),
        levels: buildNumberingLevels(),
      })),
    },
    sections: [
      {
        properties: {
          page: {
            size: { width: PAGE_WIDTH_DXA, height: 15840 },
            margin: { top: MARGIN_DXA, bottom: MARGIN_DXA, left: MARGIN_DXA, right: MARGIN_DXA },
          },
        },
        children,
      },
    ],
  });

}

async function buildDocx(nodes, outputPath, theme) {
  const buffer = await Packer.toBuffer(buildDocument(nodes, theme));
  fs.writeFileSync(outputPath, buffer);
}

function textRun(node, base) {
  return new TextRun({ text: node.text, ...runProps(node.style, base) });
}

/** Alignment and spacing for headings and paragraphs. */
function layoutProps(node) {
  return {
    alignment: node.align === "center" ? AlignmentType.CENTER : undefined,
    spacing: node.spaceBefore ? { before: twips(node.spaceBefore) } : undefined,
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
          bullet: { level: node.level || 0 },
          children: [textRun(node, theme.body)],
        }),
      ];

    case "numbered":
      return [
        new Paragraph({
          numbering: { reference: numberedListReference(node.listId), level: node.level || 0 },
          children: [textRun(node, theme.body)],
        }),
      ];

    case "table":
      return [buildTable(node, theme)];

    case "code":
      return buildCodeBlock(node);

    case "callout":
      return [buildCallout(node)];

    case "image":
      return buildImage(node);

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
  const widths = distributeWidths(CONTENT_WIDTH_DXA, colCount);

  const rows = node.rows.map(
    (cells, rowIdx) =>
      new TableRow({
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
                  children: [new TextRun({ text: cellText, ...(rowIdx === 0 ? headerRun : cellRun) })],
                }),
              ],
            }),
        ),
      }),
  );

  return new Table({
    width: { size: CONTENT_WIDTH_DXA, type: WidthType.DXA },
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
        spacing: { before: 0, after: 0 },
        children: [new TextRun({ text: line.length ? line : " ", ...run })],
      }),
  );
}

function buildCallout(node) {
  const style = CALLOUT_STYLES[node.kind] || CALLOUT_STYLES.note;
  const border = { style: BorderStyle.SINGLE, size: 6, color: style.border };
  return new Table({
    width: { size: CONTENT_WIDTH_DXA, type: WidthType.DXA },
    columnWidths: [CONTENT_WIDTH_DXA],
    rows: [
      new TableRow({
        children: [
          new TableCell({
            width: { size: CONTENT_WIDTH_DXA, type: WidthType.DXA },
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

function buildImage(node) {
  try {
    const data = fs.readFileSync(node.file);
    const { width, height } = getPngSize(data);
    if (!width || !height) return [];

    const targetWidth = Math.min(width, CONTENT_WIDTH_PX);
    const targetHeight = Math.round(height * (targetWidth / width));

    return [
      new Paragraph({
        alignment: AlignmentType.CENTER,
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
