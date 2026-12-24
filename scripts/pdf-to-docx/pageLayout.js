"use strict";

/**
 * Measures the page from line and picture positions: margins, running headers
 * and footers, table columns, and the space around each block. All values are
 * in points, with y growing downwards.
 *
 * A line's box ends at its descenders, which is also where Word ends a line, so
 * distances are measured from bottom edge to bottom edge.
 */

const LINE_HEIGHT = 1.22; // height of a single-spaced line, relative to the font size
const DESCENT = 0.25; // part of the font size below the baseline, where pictures sit
const DEFAULT_MARGIN = 72;
const MIN_MARGIN = 18;
const MAX_MARGIN = 90; // text starting further in than this is indented, not at the margin
const FIT_SLACK = 0.5; // makes the text area slightly wider so full lines don't wrap early
const DEFAULT_CELL_PADDING = 5.4; // Word's default left and right cell padding
const MAX_CELL_PADDING = 14;
const LAST_COLUMN_SLACK = 1;
const TABLE_BORDER_WIDTH = 0.5; // each row is this much taller than its content
const MAX_GAP = 300;

const median = (values) => {
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.floor(sorted.length / 2)];
};
const minOf = (values) => values.reduce((a, b) => Math.min(a, b), Infinity);
const maxOf = (values) => values.reduce((a, b) => Math.max(a, b), -Infinity);
const clamp = (value, low, high) => Math.min(Math.max(value, low), high);
const sizeOf = (style, fallback) => (style && style.size) || fallback;

/** Page size and margins, or null when positions are unknown. */
function measurePage(pages, bodySize) {
  const sized = pages.find((p) => p.width && p.height);
  const kept = pages.map((p) => p.lines.filter((l) => !l.blank && !l.removed && l.geom));
  const all = kept.flat();
  if (!sized || !all.length) return null;

  const { width, height } = sized;
  const pictures = pages.flatMap((p) => p.imageBoxes);
  const margin = (value) => (value > MAX_MARGIN ? DEFAULT_MARGIN : Math.max(value, MIN_MARGIN));

  const left = margin(minOf(all.map((l) => l.geom.xMin)) - FIT_SLACK);
  const right = Math.max(MIN_MARGIN, Math.min(left, width - maxOf(all.map((l) => l.geom.xMax)) - FIT_SLACK));
  const firstTops = kept.filter((lines) => lines.length).map((lines) => minOf(lines.map((l) => l.geom.yMax - LINE_HEIGHT * sizeOf(l.style, bodySize))));
  const top = margin(minOf([...firstTops, ...pictures.map((b) => b.top)]));
  const lowest = maxOf([...all.map((l) => l.geom.yMax), ...pictures.map((b) => b.top + b.height)]);
  const bottom = Math.max(MIN_MARGIN, Math.min(top, height - lowest));
  return { width, height, left, right, top, bottom };
}

/**
 * Splits text into literal pieces and fields. A number that goes up by one per
 * page is the page number; a constant one after "of" or "/" that equals the
 * page count is the total.
 */
function toFields(textByPage, pageCount) {
  const entries = [...textByPage];
  const numbers = entries.map(([page, text]) => [page, (text.match(/\d+/g) || []).map(Number)]);
  const pieces = entries[0][1].split(/(\d+)/);
  let firstNumber;
  let index = -1;
  const fields = pieces.map((piece, i) => {
    if (i % 2 === 0) return piece;
    index += 1;
    const values = numbers.map(([page, found]) => [page, found[index]]);
    const start = values[0][1] - values[0][0];
    if (values.length > 1 && values.every(([page, value]) => value - page === start)) {
      firstNumber = start;
      return { field: "page" };
    }
    const isTotal = /(\bof|\/)\s*$/i.test(pieces[i - 1]) && values.every(([, value]) => value === pageCount);
    return isTotal ? { field: "pages" } : piece;
  });
  return { fields: fields.filter((f) => f !== ""), firstNumber };
}

/**
 * Turns the lines marked as running headers and footers into content for Word's
 * own header and footer. `line.runningKey` groups the same line across pages.
 */
function measureRunningLines(pages, page) {
  const groups = new Map();
  pages.forEach((p, pageIndex) => {
    for (const line of p.lines) {
      if (!line.runningKey || !line.geom) continue;
      const edge = line.geom.yMax < page.height / 2 ? "header" : "footer";
      const key = `${edge}:${line.runningKey}`;
      if (!groups.has(key)) groups.set(key, { edge, lines: new Map() });
      groups.get(key).lines.set(pageIndex, line);
    }
  });

  const result = { header: [], footer: [], firstNumber: undefined, differentFirstPage: false };
  for (const { edge, lines } of groups.values()) {
    if (lines.size < 2) continue;
    const [[, sample]] = lines;
    const sameParts = [...lines.values()].every((l) => l.geom.parts.length === sample.geom.parts.length);
    const parts = (sameParts ? sample.geom.parts : [sample.geom]).map((part, i) => {
      const texts = new Map([...lines].map(([n, l]) => [n, sameParts ? l.geom.parts[i].text : l.geom.text]));
      const { fields, firstNumber } = toFields(texts, pages.length);
      if (firstNumber !== undefined) result.firstNumber = firstNumber;
      return { fields, align: alignmentOf(part, page) };
    });
    const onFirstPage = lines.has(0);
    if (!onFirstPage) result.differentFirstPage = true;
    result[edge].push({ parts, style: sample.style, onFirstPage, bottom: sample.geom.yMax });
  }

  const byPosition = (a, b) => a.bottom - b.bottom;
  result.header.sort(byPosition);
  result.footer.sort(byPosition);
  if (result.header.length) {
    const first = result.header[0];
    result.headerDistance = Math.max(0, first.bottom - LINE_HEIGHT * sizeOf(first.style, 0));
  }
  if (result.footer.length) result.footerDistance = Math.max(0, page.height - result.footer[result.footer.length - 1].bottom);
  return result;
}

function alignmentOf({ xMin, xMax }, page) {
  const fromLeft = xMin - page.left;
  const fromRight = page.width - page.right - xMax;
  if (Math.abs(fromLeft - fromRight) < 12) return "center";
  return fromLeft < fromRight ? "left" : "right";
}

/**
 * Column widths and cell padding of a table. `isRowStart[i]` tells whether line
 * i begins a row. Column edges come from where the cell text starts. Only the
 * right edge has to be estimated: wrapped text nearly fills the last column,
 * and without any the table is taken to reach the margin.
 */
function measureTable(lines, isRowStart, columnCount, page, bodySize) {
  if (!page || !lines.every((l) => l.geom)) return {};
  const complete = lines.filter((l) => l.geom.parts.length === columnCount);
  if (!complete.length) return {};
  const starts = Array.from({ length: columnCount }, (_, c) => minOf(complete.map((l) => l.geom.parts[c].xMin)));

  const inset = starts[0] - page.left;
  const paddingX = inset > 1 && inset <= MAX_CELL_PADDING ? inset : DEFAULT_CELL_PADDING;
  const inLastColumn = (l) => l.geom.parts.filter((p) => p.xMin >= starts[columnCount - 1] - 2);
  const pageRight = page.width - page.right;
  const wraps = lines.some((l, i) => !isRowStart[i] && inLastColumn(l).length);
  const textRight = maxOf(lines.flatMap(inLastColumn).map((p) => p.xMax));
  const right = wraps ? Math.min(pageRight, textRight + paddingX + LAST_COLUMN_SLACK) : pageRight;

  const edges = [...starts.map((x) => x - paddingX), right];
  const columnWidths = starts.map((_, c) => edges[c + 1] - edges[c]);

  const gaps = lines.slice(1).map((l, i) => ({ gap: l.geom.yMax - lines[i].geom.yMax, row: isRowStart[i + 1] }));
  const wrapped = gaps.filter((g) => !g.row).map((g) => g.gap);
  const linePitch = wrapped.length ? median(wrapped) : LINE_HEIGHT * sizeOf(lines[0].style, bodySize);
  const rowGaps = gaps.filter((g) => g.row).map((g) => g.gap);
  const paddingY = rowGaps.length ? clamp((median(rowGaps) - linePitch - TABLE_BORDER_WIDTH) / 2, 0, 20) : 0;

  const usable = columnWidths.every((w) => w > 2 * paddingX + 4);
  return {
    columnWidths: usable ? columnWidths : undefined,
    indent: usable ? Math.max(0, edges[0] - page.left) : undefined,
    cellPadding: { x: paddingX, y: paddingY },
    linePitch,
  };
}

const kindOf = (node, bodySize) => `${node.type}:${node.level || ""}:${sizeOf(node.style, bodySize)}`;
const isBoxed = (node) => node.type === "table" || node.type === "callout";

/** Line spacing of every text node: its own when it has several lines, else that of similar text. */
function measureLinePitch(nodes, bodySize) {
  const known = new Map();
  for (const node of nodes) {
    if (node.linePitch || !node.source || !node.source.every((l) => l.geom)) continue;
    const size = sizeOf(node.style, bodySize);
    const pitches = node.source
      .slice(1)
      .map((l, i) => l.geom.yMax - node.source[i].geom.yMax)
      .filter((p) => p >= size && p <= size * 3);
    if (!pitches.length) continue;
    node.linePitch = median(pitches);
    const kind = kindOf(node, bodySize);
    known.set(kind, [...(known.get(kind) || []), node.linePitch]);
  }
  for (const node of nodes) {
    if (node.linePitch || !node.source) continue;
    const similar = known.get(kindOf(node, bodySize));
    node.linePitch = similar ? median(similar) : LINE_HEIGHT * sizeOf(node.style, bodySize);
  }
}

/** Top and bottom edge a node will have in Word, or null when unknown. */
function edgesOf(node, bodySize) {
  if (node.type === "image") {
    if (node.top === undefined) return null;
    return { top: node.top, bottom: node.top + node.height + DESCENT * bodySize };
  }
  if (!node.source || !node.source.length || !node.source.every((l) => l.geom)) return null;
  const padding = node.cellPadding ? node.cellPadding.y : 0;
  return {
    top: node.source[0].geom.yMax - node.linePitch - padding,
    bottom: node.source[node.source.length - 1].geom.yMax + padding,
  };
}

/**
 * A heading that opens a page gets a page break if it would also have fitted,
 * with two lines of text, at the end of the page before.
 */
function markPageBreaks(nodesByPage, page, bodySize) {
  nodesByPage.forEach((nodes, i) => {
    const [first] = nodes;
    const above = i > 0 && nodesByPage[i - 1].map((n) => edgesOf(n, bodySize)).filter(Boolean);
    if (!first || first.type !== "heading" || !above || !above.length) return;
    const room = page.height - page.bottom - maxOf(above.map((e) => e.bottom));
    first.pageBreakBefore = room >= first.linePitch + 2 * LINE_HEIGHT * bodySize;
  });
}

/**
 * Sets the space above each node from its distance to the one before it. Tables
 * can't have space above them in Word, so there it goes below the previous node.
 * A node that opens a page has nothing to measure against and gets the usual
 * space for its kind, in case it lands mid-page in Word.
 */
function measureSpacing(nodesByPage, page, bodySize) {
  measureLinePitch(nodesByPage.flat(), bodySize);
  markPageBreaks(nodesByPage, page, bodySize);
  const seen = new Map();
  const unmeasured = [];

  nodesByPage.forEach((nodes, pageIndex) => {
    nodes.forEach((node, i) => {
      const edges = edgesOf(node, bodySize);
      const previous = nodes[i - 1];
      const above = previous && edgesOf(previous, bodySize);
      if (i === 0 && (pageIndex === 0 || node.pageBreakBefore)) {
        const fromMargin = edges ? edges.top - page.top : 0;
        node.spaceBefore = fromMargin > 3 ? Math.min(fromMargin, page.height / 2) : 0;
      } else if (edges && above) {
        const gap = clamp(edges.top - above.bottom, 0, MAX_GAP);
        if (isBoxed(node)) {
          previous.spaceAfter = gap;
        } else {
          node.spaceBefore = gap;
          const kind = kindOf(node, bodySize);
          seen.set(kind, [...(seen.get(kind) || []), gap]);
        }
      } else if (!isBoxed(node)) {
        unmeasured.push(node);
      }
    });
  });

  for (const node of unmeasured) {
    const similar = seen.get(kindOf(node, bodySize));
    if (similar) node.spaceBefore = median(similar);
  }
}

/** Indents of list items, from where the marker and the text start. Items that fit on one line use those of their level. */
function measureIndents(nodes, page) {
  const known = new Map();
  const items = nodes.filter((n) => n.type === "bullet" || n.type === "numbered");
  for (const item of items) {
    const [first, second] = item.source;
    if (!first.geom) continue;
    const marker = first.geom.xMin;
    const text = [first.style && first.style.xMin, second && second.geom && second.geom.xMin].find((x) => x > marker + 2);
    if (!text || text - marker > 72) continue;
    item.indent = { left: text - page.left, hanging: text - marker };
    const key = `${item.type}:${item.level}`;
    known.set(key, [...(known.get(key) || []), item.indent]);
  }
  for (const item of items) {
    const similar = !item.indent && known.get(`${item.type}:${item.level}`);
    if (similar) item.indent = similar[0];
  }
}

module.exports = { alignmentOf, measurePage, measureRunningLines, measureTable, measureSpacing, measureIndents };
