"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const { parseDocument, _internal } = require("../scripts/pdf-to-docx/parseDocument");
const { parseImageList, dropRepeatedImages } = require("../scripts/pdf-to-docx/extractImages");
const { parseHtmlXml, parseBboxLayout } = require("../scripts/pdf-to-docx/layoutInfo");

const { calloutMatch, detectTable, headingLevelFromText } = _internal;

// ---------------------------------------------------------------------------
// callout detection
// ---------------------------------------------------------------------------

test("callout: keyword with colon matches, case-insensitive", () => {
  assert.ok(calloutMatch("WARNING: do not do this"));
  assert.ok(calloutMatch("Note: remember to save"));
  assert.equal(calloutMatch("note: lower")[1], "note");
});

test("callout: shouted keyword without colon matches", () => {
  assert.ok(calloutMatch("WARNING never commit secrets"));
  assert.ok(calloutMatch("SCREENSHOT REQUIRED capture this"));
});

test("callout: a word that merely starts with a keyword does not match", () => {
  assert.equal(calloutMatch("Notebooks are great"), null);
  assert.equal(calloutMatch("Importantly, we ship"), null);
});

// ---------------------------------------------------------------------------
// table detection
// ---------------------------------------------------------------------------

test("table: consistent multi-space columns form rows", () => {
  const lines = [
    { raw: "Name        Age        City" },
    { raw: "Alice       30         NY" },
    { raw: "Bob         25         LA" },
  ];
  const rows = detectTable(lines);
  assert.equal(rows.length, 3);
  assert.deepEqual(rows[0], ["Name", "Age", "City"]);
  assert.deepEqual(rows[2], ["Bob", "25", "LA"]);
});

test("table: a single column (prose) is not a table", () => {
  const lines = [{ raw: "Just a sentence here" }, { raw: "And another one" }];
  assert.equal(detectTable(lines), null);
});

test("table: multi-line cells are folded into their row", () => {
  // Right column wraps to extra lines (empty left column), and the left
  // column itself wraps once ("something") - both must fold into the row.
  const lines = [
    { raw: " Pillar                     What it means" },
    { raw: " The landscape is the map    There is no minimap or quest marker. The lit" },
    { raw: "                             lighthouse shows above the tree line." },
    { raw: " Every action restores       Each interaction changes the world: a battery" },
    { raw: " something                   disappears, the beacon is lit." },
  ];
  const rows = detectTable(lines);
  assert.equal(rows.length, 3, "header + 2 data rows");
  assert.equal(rows[1][0], "The landscape is the map");
  assert.match(rows[1][1], /minimap.*tree line\./);
  assert.equal(rows[2][0], "Every action restores something", "wrapped left cell merged");
  assert.match(rows[2][1], /Each interaction.*beacon is lit\./);
});

/** Builds one page of layout text plus matching geometry from [y, left, right] lines. */
function tablePage(lines) {
  const height = 10;
  const text = lines.map(([, left, right]) => ` ${left.padEnd(44)}${right}`.trimEnd()).join("\n");
  const geomLines = lines.flatMap(([y, left, right]) =>
    [[71, left], [251, right]].filter(([, t]) => t).map(([xMin, t]) => ({ text: t, xMin, yMin: y, yMax: y + height })),
  );
  return { text, layout: { fontLines: [], images: [], geomLines, height: 792 } };
}

const parsePages = (...pages) =>
  parseDocument(pages.map((p) => p.text), [], { usable: true, pages: pages.map((p) => p.layout) }).nodes;

test("table: long left cells stay in one row when line spacing shows where rows start", () => {
  const nodes = parsePages(
    tablePage([
      [100, "Challenge", "Solution"],
      [120, "The gameplay was built in a test map", "We copied the actors and"],
      [132, "(L_TestGameplay), but the game starts in", "placed them along a route."],
      [144, "the landscape map.", ""],
      [164, "World Partition shows nothing in the", "We loaded only the regions"],
      [176, "editor until a region is loaded.", "we were editing."],
      [196, "Packaging failed because of a", "We disabled the plugin."],
      [208, "Disabled plugin.", ""],
    ]),
  );
  assert.deepEqual(nodes.map((n) => n.type), ["table"]);
  assert.deepEqual(nodes[0].rows, [
    ["Challenge", "Solution"],
    ["The gameplay was built in a test map (L_TestGameplay), but the game starts in the landscape map.", "We copied the actors and placed them along a route."],
    ["World Partition shows nothing in the editor until a region is loaded.", "We loaded only the regions we were editing."],
    ["Packaging failed because of a Disabled plugin.", "We disabled the plugin."],
  ]);
});

test("table: short lowercase names are rows, not wrapped text", () => {
  const lines = ["Name       Memory     Region", "small      2 GB       eu-west", "medium     8 GB       us-east"].map((raw) => ({ raw }));
  assert.equal(detectTable(lines)?.length, 3);
});

test("table: extra space under the header does not merge the single-line rows below it", () => {
  const [table] = parsePages(tablePage([[100, "Name", "Region"], [122, "Small", "eu"], [134, "Medium", "us"], [146, "Large", "ap"]]));
  assert.equal(table.rows.length, 4);
});

test("table: a page break with a repeated header does not split the table", () => {
  const before = tablePage([[580, "Feature", "Where"], [600, "Variables", "On the keeper"], [620, "Constants", "On the panel"]]);
  const after = tablePage([[70, "Feature", "Where"], [90, "Functions", "On the door"], [110, "Events", "On the panel"]]);
  before.text = `An opening paragraph.\n\nA second one.\n\n${before.text}`;
  after.text = `${after.text}\n\nText after the table.\n\nThe last line.`;
  const nodes = parsePages(before, after);
  assert.deepEqual(nodes.map((n) => n.type), ["paragraph", "paragraph", "table", "paragraph", "paragraph"]);
  assert.deepEqual(nodes[2].rows.map((r) => r[0]), ["Feature", "Variables", "Constants", "Functions", "Events"]);
});

test("table: tables with different headers on consecutive pages stay separate", () => {
  const nodes = parsePages(
    tablePage([[600, "Feature", "Where"], [620, "Variables", "On the keeper"]]),
    tablePage([[70, "Member", "Role"], [90, "Alex", "Design"]]),
  );
  assert.equal(nodes.length, 2);
});

// ---------------------------------------------------------------------------
// text-only heading heuristics
// ---------------------------------------------------------------------------

test("heading (text mode): ALL CAPS short line is H1", () => {
  assert.equal(headingLevelFromText("INSTALLATION"), 1);
});

test("heading (text mode): numbered section is H2", () => {
  assert.equal(headingLevelFromText("2.1 Prerequisites"), 2);
});

test("heading (text mode): a sentence is not a heading", () => {
  assert.equal(headingLevelFromText("This is a normal sentence that ends with a period."), null);
});

// ---------------------------------------------------------------------------
// pdfimages -list parsing
// ---------------------------------------------------------------------------

test("parseImageList: reads page and type columns, skips header", () => {
  const out = [
    "page   num  type   width height color comp bpc  enc interp  object ID",
    "--------------------------------------------------------------------",
    "   1     0  image     400   250  rgb     3   8  image  no        12  0",
    "   3     1  smask     400   250  gray    1   8  image  no        15  0",
  ].join("\n");
  const rows = parseImageList(out);
  assert.equal(rows.length, 2);
  assert.deepEqual(rows[0], { page: 1, type: "image" });
  assert.equal(rows[1].type, "smask");
});

// ---------------------------------------------------------------------------
// numbering independence (the bug found in manual testing)
// ---------------------------------------------------------------------------

test("two separate numbered lists get distinct listIds and each restarts", () => {
  const page = ["1. First item", "2. Second item", "", "Some paragraph in between.", "", "1. Fresh list", "2. Second"].join("\n");
  const { nodes } = parseDocument([page], [], null);
  const numbered = nodes.filter((n) => n.type === "numbered");
  assert.equal(numbered.length, 4);
  const ids = [...new Set(numbered.map((n) => n.listId))];
  assert.equal(ids.length, 2, "the two lists must not share a numbering instance");
});

// ---------------------------------------------------------------------------
// header/footer removal
// ---------------------------------------------------------------------------

test("markRepeatedMargins: strips repeated header and page numbers", () => {
  const bodies = ["Installation steps go here.", "Configuration details follow.", "Troubleshooting advice last."];
  const mk = (n) => `Confidential Header\n\n${bodies[n - 1]}\n\nPage ${n} of 3`;
  const pages = _internal.annotatePages([mk(1), mk(2), mk(3)], null);
  const removed = _internal.markRepeatedMargins(pages);
  assert.ok(removed >= 6, `expected >=6 removed, got ${removed}`);
  const survived = pages.flatMap((p) => p.lines.filter((l) => !l.blank && !l.removed).map((l) => l.text));
  assert.ok(survived.every((t) => !/^Page \d+ of 3$/.test(t)), "page numbers should be gone");
  assert.ok(survived.every((t) => t !== "Confidential Header"), "repeated header should be gone");
  assert.ok(survived.some((t) => /Installation steps|Configuration details|Troubleshooting advice/.test(t)), "body must survive");
});

// ---------------------------------------------------------------------------
// repeated-image (logo) dropping
// ---------------------------------------------------------------------------

test("dropRepeatedImages: keeps all when fewer than 3 pages", () => {
  const imgs = [{ page: 1 }, { page: 2 }];
  const { kept, dropped } = dropRepeatedImages(imgs, 2);
  assert.equal(kept.length, 2);
  assert.equal(dropped.length, 0);
});

// ---------------------------------------------------------------------------
// layoutInfo XML parsers
// ---------------------------------------------------------------------------

test("parseHtmlXml: reads font size, bold and mono family", () => {
  const xml = `<pdf2xml>
<page number="1">
  <fontspec id="0" size="24" family="Helvetica-Bold"/>
  <fontspec id="1" size="11" family="Helvetica"/>
  <fontspec id="2" size="20" family="Courier"/>
  <text font="0"><b>Big Heading</b></text>
  <text font="1">normal body text</text>
  <text font="2">code_line()</text>
</page>
</pdf2xml>`;
  const pages = parseHtmlXml(xml);
  assert.equal(pages.length, 1);
  const [h, body, code] = pages[0].fontLines;
  assert.equal(h.text, "Big Heading");
  assert.ok(h.bold);
  assert.ok(h.size > body.size);
  assert.ok(code.mono);
  assert.ok(!body.mono);
});

test("parseBboxLayout: reads per-line boxes", () => {
  const html = `<doc>
<page width="612" height="792">
  <line xMin="72" yMin="100" xMax="300" yMax="112"><word>Hello</word> <word>World</word></line>
</page>
</doc>`;
  const pages = parseBboxLayout(html);
  assert.equal(pages[0].height, 792);
  assert.equal(pages[0].geomLines[0].text, "Hello World");
  assert.equal(pages[0].geomLines[0].yMin, 100);
});
