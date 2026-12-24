"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const JSZip = require("jszip");
const { Packer } = require("docx");

const { parseDocument } = require("../scripts/pdf-to-docx/parseDocument");
const { buildDocument } = require("../scripts/pdf-to-docx/buildDocx");

const BODY = { family: "Calibri", size: 11, color: "000000", bold: false, italic: false, mono: false };

/**
 * Builds a page from visual lines: [yMin, [[xMin, xMax, text], ...], font overrides].
 * Several pieces on one line are table cells, spaced apart like pdftotext does,
 * which also prints a blank line for a large gap.
 */
function page(lines, { images = [], width = 612, height = 792 } = {}) {
  const out = { width, height, images, fontLines: [], geomLines: [] };
  const text = lines.map(([yMin, pieces, font], i) => {
    const blank = i > 0 && yMin - lines[i - 1][0] > 25 ? "\n" : "";
    const style = { ...BODY, ...font };
    for (const [xMin, xMax, piece] of pieces) {
      out.fontLines.push({ ...style, text: piece });
      out.geomLines.push({ text: piece, xMin, xMax, yMin, yMax: yMin + style.size });
    }
    return blank + pieces.reduce((row, [xMin, , piece]) => row.padEnd(Math.round(xMin / 4)) + piece, "");
  });
  return { text: text.join("\n"), layout: out };
}

const parse = (pages, images = []) =>
  parseDocument(pages.map((p) => p.text), images, { usable: true, pages: pages.map((p) => p.layout) });

const near = (actual, expected, tolerance = 1) =>
  assert.ok(Math.abs(actual - expected) <= tolerance, `${actual} is not within ${tolerance} of ${expected}`);

async function xmlOf(result, part) {
  const doc = buildDocument(result.nodes, result.theme, result.layout);
  const zip = await JSZip.loadAsync(await Packer.toBuffer(doc));
  const names = Object.keys(zip.files).filter((n) => part.test(n));
  return (await Promise.all(names.map((n) => zip.file(n).async("string")))).join("\n");
}

const full = (y, text) => [y, [[65, 547, text]]];
const numbered = (n, footer = `Report • Page ${n}`) =>
  page([
    full(70, `Unique opening text for page number ${["one", "two", "three"][n - 1]}`),
    full(86, `followed by more words ${["alpha", "beta", "gamma"][n - 1]}`),
    full(120, `and then a different ending ${["red", "green", "blue"][n - 1]}`),
    ...(footer ? [[745, [[259, 353, footer]], { size: 9, color: "7E7E7E" }]] : []),
  ]);

test("a repeated footer becomes a Word footer with a live page number", async () => {
  const result = parse([numbered(1), numbered(2), numbered(3)]);
  assert.ok(!result.nodes.some((n) => /Report/.test(n.text)), "the footer is not in the body");
  const footer = await xmlOf(result, /word\/footer/);
  assert.match(footer, /Report • Page .*<w:instrText[^>]*>PAGE</s);
  assert.match(await xmlOf(result, /word\/styles/), /w:styleId="PdfFooter1".*?<w:color w:val="7E7E7E"\/>/s);
  assert.match(footer, /<w:pStyle w:val="PdfFooter1"\/>/);
  assert.match(footer, /<w:jc w:val="center"\/>/);
  assert.doesNotMatch(await xmlOf(result, /word\/document/), /<w:titlePg/);
});

test("a footer missing from the cover stays off the first page and numbering follows the PDF", async () => {
  const result = parse([numbered(1, null), numbered(2, "Page 1 of 3"), numbered(3, "Page 2 of 3")]);
  const body = await xmlOf(result, /word\/document/);
  assert.match(body, /<w:titlePg\/>/);
  assert.match(body, /<w:pgNumType w:start="0"/);
  assert.match(await xmlOf(result, /word\/footer/), /PAGE<.* of .*NUMPAGES</s);
});

test("header text on the left and right keeps both sides", async () => {
  const withHeader = (n) => {
    const p = numbered(n, null);
    const h = page([[30, [[65, 120, "Acme"], [480, 547, "Draft"]], { size: 9 }]]);
    h.text = `${h.text}\n\n${p.text}`;
    h.layout.geomLines.push(...p.layout.geomLines);
    h.layout.fontLines.push(...p.layout.fontLines);
    return h;
  };
  const header = await xmlOf(parse([1, 2, 3].map(withHeader)), /word\/header/);
  assert.match(header, /<w:tab w:val="right"/);
  assert.match(header, /Acme.*<w:tab\/>.*Draft/s);
});

test("page size and margins come from the PDF", () => {
  const { layout } = parse([page([full(70, "A line across the page"), full(86, "and one more")], { width: 595, height: 842 })]);
  assert.deepEqual([layout.width, layout.height], [595, 842]);
  near(layout.left, 65);
  near(layout.right, 48);
});

test("line spacing and the gaps between paragraphs are kept", () => {
  const { nodes } = parse([
    page([
      full(100, "First paragraph, first line that runs on"),
      full(115.5, "first paragraph, second line."),
      full(115.5 + 15.5 + 7, "Second paragraph after a gap", ),
      full(115.5 + 31 + 7, "and its second line."),
    ].map(([y, p], i) => [y, p, i < 2 ? {} : { color: "222222" }])),
  ]);
  assert.equal(nodes.length, 2);
  near(nodes[0].linePitch, 15.5, 0.1);
  near(nodes[1].spaceBefore, 7, 0.1);
});

test("list items keep their gaps and indents", () => {
  const { nodes } = parse([
    page([
      full(100, "An introduction to the list below"),
      [120, [[79, 500, "• The first item that wraps"]]],
      [133.4, [[92, 200, "onto a second line"]]],
      [150, [[79, 300, "• The second item"]]],
    ]),
  ]);
  const [, first, second] = nodes;
  assert.deepEqual([first.type, second.type], ["bullet", "bullet"]);
  near(second.spaceBefore, 16.6 - 13.4, 0.1);
  near(first.indent.left, 27, 1);
  near(first.indent.hanging, 13, 0.1);
});

const TABLE = [
  [120, [[71, 100, "Pillar"], [201, 300, "Meaning"]]],
  [140, [[71, 170, "The landscape is the map"], [201, 527, "There is no minimap or quest marker in the game"]]],
  [152.2, [[201, 400, "so players look around."]]],
  [172, [[71, 150, "Calm, not combat"], [201, 400, "There are no enemies."]]],
];

test("table columns get the widths and cell padding of the PDF", async () => {
  const result = parse([page([full(80, "Text above the table"), ...TABLE, full(200, "Text below the table")])]);
  const table = result.nodes.find((n) => n.type === "table");
  near(table.columnWidths[0], 130, 1);
  near(table.columnWidths[1], 338, 6);
  near(table.cellPadding.y, 3.6, 0.2);
  const xml = await xmlOf(result, /word\/document/);
  const [a, b] = [...xml.matchAll(/<w:gridCol w:w="(\d+)"/g)].map((m) => Number(m[1]));
  near(b / a, 338 / 130, 0.1);
  assert.equal((xml.match(/<w:tblHeader\/>/g) || []).length, 1, "only the first row repeats on the next page");
});

test("a table continued on the next page is as wide as its widest part", () => {
  const part = (y, right) =>
    page([
      [y, [[71, 120, "Feature"], [201, 260, "Where"]]],
      [y + 20, [[71, 130, "Variables"], [201, right, right > 500 ? "Longer text here" : "Shorter one"]]],
      [y + 32.2, [[201, 300, right > 500 ? "continues on this line" : "and goes on below"]]],
      [y + 52, [[71, 130, `Row ${right > 500 ? "two" : "one"}`], [201, 260, "Short"]]],
    ]);
  const first = page([full(400, "Text at the left margin above the table")]);
  const start = part(500, 480);
  first.text += `\n\n${start.text}`;
  first.layout.fontLines.push(...start.layout.fontLines);
  first.layout.geomLines.push(...start.layout.geomLines);
  const { nodes } = parse([first, part(70, 527)]);
  assert.deepEqual(nodes.map((n) => [n.type, n.rows && n.rows.length]), [["paragraph", undefined], ["table", 5]]);
  near(nodes[1].columnWidths[1], 527 + 6.5 + 1 - (201 - 6.5), 1);
});

test("a heading that opens a page starts a new one if the page before had room for it", () => {
  const heading = [70, [[65, 160, "Inspiration"]], { size: 13, bold: true }];
  const opensPage = (lastLineY) => {
    const { nodes } = parse([page([full(70, "The first page starts here"), full(lastLineY, "and it ends here")]), page([heading, full(95, "Text under the heading")])]);
    return nodes.find((n) => n.type === "heading").pageBreakBefore;
  };
  assert.equal(opensPage(650), true);
  assert.equal(opensPage(705), false);
});

test("bullets keep the marker used in the PDF", async () => {
  const result = parse([page([full(70, "Intro text"), [100, [[79, 300, "• Round"]]], [114, [[79, 300, "• Second"]]], full(150, "Between the lists"), [180, [[79, 300, "- Dash"]]]])]);
  const numbering = await xmlOf(result, /word\/numbering/);
  assert.match(numbering, /<w:lvlText w:val="•"\/>/);
  assert.match(numbering, /<w:lvlText w:val="-"\/>/);
});

test("a picture keeps the size it had on the page", () => {
  const { nodes } = parse(
    [page([full(80, "Above the picture"), full(400, "Below the picture")], { images: [{ top: 100, left: 81, width: 450, height: 281 }] })],
    [{ file: "x.png", page: 1, ordinal: 0, pageImageCount: 1 }],
  );
  assert.deepEqual([nodes[1].type, nodes[1].width, nodes[1].height], ["image", 450, 281]);
  near(nodes[1].spaceBefore, 9, 0.1);
  assert.equal(nodes[1].align, "center");
});

test("a picture at the left margin stays there", () => {
  const { nodes } = parse(
    [page([full(80, "Above the picture"), full(400, "Below the picture")], { images: [{ top: 100, left: 65, width: 300, height: 200 }] })],
    [{ file: "x.png", page: 1, ordinal: 0, pageImageCount: 1 }],
  );
  assert.equal(nodes[1].align, "left");
});

test("without geometry there is no layout and the document still builds", async () => {
  const result = parseDocument(["Some text here."], [], null);
  assert.equal(result.layout, null);
  assert.match(await xmlOf(result, /word\/document/), /Some text here/);
});
