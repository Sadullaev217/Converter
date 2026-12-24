"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const { parseDocument } = require("../scripts/pdf-to-docx/parseDocument");
const { parseHtmlXml, parseBboxLayout, wordFontName } = require("../scripts/pdf-to-docx/layoutInfo");
const { buildDocument, readableColor } = require("../scripts/pdf-to-docx/buildDocx");
const { Packer } = require("docx");

const BODY = { family: "Calibri", size: 11, color: "000000", bold: false, italic: false, mono: false };

/** One 612x792 page. Lines are [y, xMin, xMax, text, font overrides]. */
function parsePage(lines) {
  const page = { fontLines: [], images: [], geomLines: [], height: 792, width: 612 };
  const text = lines.map(([y, xMin, xMax, line, font]) => {
    const style = { ...BODY, ...font };
    page.fontLines.push({ text: line, ...style });
    page.geomLines.push({ text: line, xMin, xMax, yMin: y, yMax: y + style.size });
    return line;
  });
  return parseDocument([text.join("\n")], [], { usable: true, pages: [page] });
}

const BODY_LINES = [
  [400, 65, 547, "A body line that runs from the left margin to the right margin"],
  [414, 65, 540, "and a second body line that belongs to the same paragraph as it."],
];

test("centred cover lines stay separate, centred and spaced; body lines still join", () => {
  const { nodes } = parsePage([
    [200, 228, 384, "Beaconfall", { size: 36, bold: true, color: "1F3863" }],
    [320, 206, 406, "GAM537, Game Development"],
    [340, 241, 371, "Dr. George K"],
    ...BODY_LINES,
  ]);
  assert.deepEqual(nodes.map((n) => [n.type, n.align]), [
    ["heading", "center"],
    ["paragraph", "center"],
    ["paragraph", "center"],
    ["paragraph", undefined],
  ]);
  assert.ok(nodes[0].spaceBefore > 100, "the title keeps its distance from the top of the page");
  assert.ok(nodes[1].spaceBefore > 60 && nodes[2].spaceBefore < 12);
  assert.match(nodes[3].text, /right margin and a second/);
});

test("a centred paragraph that wraps stays in one piece", () => {
  const { nodes } = parsePage([
    [200, 85, 527, "Figure 1. A long centred caption that fills nearly the whole line and"],
    [214, 250, 362, "then wraps once."],
    ...BODY_LINES,
  ]);
  assert.equal(nodes[0].text, "Figure 1. A long centred caption that fills nearly the whole line and then wraps once.");
});

test("a centred caption keeps its look when its first line fills the width and arrives in pieces", () => {
  const grey = { size: 9, italic: true, color: "585858" };
  const first = "Figure 12. A caption whose first line runs from margin to margin and";
  const page = {
    width: 612,
    height: 792,
    images: [],
    fontLines: [
      { ...BODY, ...grey, text: "Figure 12. A caption whose first line runs" },
      { ...BODY, ...grey, text: "from margin to margin and" },
      { ...BODY, ...grey, text: "then wraps." },
      ...BODY_LINES.map(([, , , text]) => ({ ...BODY, text })),
    ],
    geomLines: [
      { text: first, xMin: 66, xMax: 546, yMin: 200, yMax: 209 },
      { text: "then wraps.", xMin: 270, xMax: 342, yMin: 211, yMax: 220 },
      ...BODY_LINES.map(([yMin, xMin, xMax, text]) => ({ text, xMin, xMax, yMin, yMax: yMin + 11 })),
    ],
  };
  const text = page.geomLines.map((l) => l.text).join("\n");
  const [caption, body] = parseDocument([text], [], { usable: true, pages: [page] }).nodes;
  assert.deepEqual([caption.text, caption.align, caption.style.color], [`${first} then wraps.`, "center", "585858"]);
  assert.equal(body.align, undefined);
});

test("theme takes body and heading styles from the text that uses them most", () => {
  const { theme, nodes } = parsePage([
    [60, 65, 300, "Section one", { size: 17, bold: true, color: "1F3863" }],
    ...BODY_LINES,
    [500, 65, 300, "A grey note", { size: 9, italic: true, color: "585858" }],
  ]);
  assert.deepEqual([theme.body.family, theme.body.size, theme.body.color], ["Calibri", 11, "000000"]);
  assert.deepEqual([theme.headings[1].size, theme.headings[1].color, theme.headings[1].bold], [17, "1F3863", true]);
  const note = nodes[nodes.length - 1];
  assert.deepEqual([note.text, note.style.size, note.style.italic, note.style.color], ["A grey note", 9, true, "585858"]);
});

test("the docx puts common styles in Word styles and only exceptions on the text", async () => {
  const heading = { ...BODY, size: 17, bold: true, color: "1F3863" };
  const theme = { body: BODY, headings: { 1: heading } };
  const doc = buildDocument(
    [
      { type: "heading", level: 1, text: "Section one", style: heading },
      { type: "paragraph", text: "Plain body", style: BODY },
      { type: "paragraph", text: "Caption", align: "center", style: { ...BODY, size: 9, italic: true, color: "585858" } },
    ],
    theme,
  );
  const JSZip = require("jszip");
  const zip = await JSZip.loadAsync(await Packer.toBuffer(doc));
  const styles = await zip.file("word/styles.xml").async("string");
  const body = await zip.file("word/document.xml").async("string");
  assert.match(styles, /<w:docDefaults>.*w:ascii="Calibri".*<w:sz w:val="22"\/>.*<\/w:docDefaults>/s);
  assert.match(styles, /w:styleId="Heading1".*?<w:color w:val="1F3863"\/><w:sz w:val="34"\/>/s);
  assert.match(body, /<w:r><w:t xml:space="preserve">Section one<\/w:t><\/w:r>/);
  assert.match(body, /<w:r><w:t xml:space="preserve">Plain body<\/w:t><\/w:r>/);
  assert.match(body, /<w:jc w:val="center"\/>.*<w:i\/>.*<w:color w:val="585858"\/><w:sz w:val="18"\/>.*Caption/s);
});

test("without font data the document has no theme", () => {
  assert.equal(parseDocument(["Some text here."], [], null).theme, null);
});

test("wordFontName turns PDF font names into names Word knows", () => {
  const cases = {
    "BCDEEE+Calibri": "Calibri",
    "BCDIEE+ArialMT": "Arial",
    "TimesNewRomanPS-BoldItalicMT": "Times New Roman",
    "Helvetica-Bold": "Arial",
    "SegoeUI,Bold": "Segoe UI",
    "ABCDEF+OpenSans-SemiBold": "Open Sans",
    F1: null,
  };
  for (const [pdf, word] of Object.entries(cases)) assert.equal(wordFontName(pdf), word, pdf);
});

test("text colours that would vanish on the page background are dropped", () => {
  assert.equal(readableColor("FFFFFF"), undefined);
  assert.equal(readableColor("7E7E7E"), "7E7E7E");
  assert.equal(readableColor("D9E2F3", "D9E2F3"), undefined);
  assert.equal(readableColor(undefined), undefined);
});

test("the parsers read colour, italics, right edge and page width", () => {
  const [page] = parseHtmlXml(`<page number="1"><fontspec id="8" size="18" family="BCDHEE+Calibri" color="#585858"/>
<text top="1" left="1" width="1" height="1" font="8"><i>Figure 1.</i></text></page>`);
  const [line] = page.fontLines;
  assert.deepEqual([line.family, line.color, line.italic, line.bold], ["Calibri", "585858", true, false]);
  const [geom] = parseBboxLayout(`<page width="612" height="792"><line xMin="72" yMin="1" xMax="300" yMax="9"><word>Hi</word></line></page>`);
  assert.deepEqual([geom.width, geom.geomLines[0].xMax], [612, 300]);
});
