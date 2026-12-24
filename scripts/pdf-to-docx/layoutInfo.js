"use strict";

const fs = require("fs");
const path = require("path");
const { spawnSync } = require("child_process");
const { resolveTool, toolPath } = require("./checkDeps");

/**
 * Structured layout data that plain `pdftotext -layout` can't provide:
 *
 *   - pdftohtml -xml      -> per-line font size, bold and family, plus the
 *                            boxes of embedded images. Its *text* `top`
 *                            values are unreliable, so only fonts and image
 *                            boxes are taken from it.
 *   - pdftotext -bbox-layout -> per-line bounding boxes in points, used to
 *                            place images between the right paragraphs and
 *                            to tell whether a page was filled.
 *
 * Everything here is best-effort: on any failure the caller falls back to
 * the text-only heuristics in parseDocument.js.
 */

const ZOOM = 2; // pdftohtml -zoom factor; sizes/coordinates are divided back by it

const MONO_RE = /courier|consolas|menlo|monaco|monospace|mono(?![a-z])|inconsolata|lucida\s*console|cascadia|fira\s*code|jetbrains|source\s*code/i;
const BOLD_RE = /bold|black|heavy/i;

const ITALIC_RE = /italic|oblique/i;

// The PDF standard fonts and names that don't split cleanly at capitals.
const WORD_FONTS = {
  Helvetica: "Arial",
  Times: "Times New Roman",
  Courier: "Courier New",
  DejaVuSans: "DejaVu Sans",
  DejaVuSansMono: "DejaVu Sans Mono",
};

/** Font name as Word lists it ("BCDEEE+TimesNewRomanPS-BoldMT" -> "Times New Roman"), or null for a generated one. */
function wordFontName(pdfName) {
  const base = pdfName
    .replace(/^[A-Z]{6}\+/, "")
    .replace(/[-,].*$/, "")
    .replace(/(PS)?(MT)?$/, "");
  if (!base || /^([A-Z]{1,2}\d+(_\d+)?|CIDFont.*|Type3.*)$/i.test(base)) return null;
  return WORD_FONTS[base] || base.replace(/([a-z])([A-Z])/g, "$1 $2");
}

function decodeEntities(s) {
  return s.replace(/&(#x[0-9a-f]+|#\d+|lt|gt|amp|quot|apos);/gi, (match, entity) => {
    const e = entity.toLowerCase();
    if (e === "lt") return "<";
    if (e === "gt") return ">";
    if (e === "amp") return "&";
    if (e === "quot") return '"';
    if (e === "apos") return "'";
    const code = e[1] === "x" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
    try {
      return String.fromCodePoint(code);
    } catch {
      return match;
    }
  });
}

const stripTags = (s) => s.replace(/<[^>]+>/g, "");

/** Parses the XML written by `pdftohtml -xml` into per-page font lines and image boxes. */
function parseHtmlXml(xml) {
  const fonts = new Map();
  const fontRe = /<fontspec\b[^>]*\bid="(\d+)"[^>]*\bsize="([\d.]+)"[^>]*\bfamily="([^"]*)"(?:[^>]*\bcolor="#([0-9a-f]{6})")?/gi;
  let m;
  while ((m = fontRe.exec(xml))) {
    fonts.set(m[1], { size: parseFloat(m[2]) / ZOOM, family: decodeEntities(m[3]), color: (m[4] || "000000").toUpperCase() });
  }

  const pages = [];
  const pageRe = /<page\b[^>]*\bnumber="(\d+)"[^>]*>([\s\S]*?)<\/page>/g;
  while ((m = pageRe.exec(xml))) {
    const body = m[2];
    const fontLines = [];
    const textRe = /<text\b(?:[^>]*\bleft="(-?\d+)")?[^>]*\bfont="(\d+)"[^>]*>([\s\S]*?)<\/text>/g;
    let t;
    while ((t = textRe.exec(body))) {
      const font = fonts.get(t[2]);
      if (!font) continue;
      const inner = t[3];
      const text = decodeEntities(stripTags(inner)).replace(/\s+/g, " ").trim();
      if (!text) continue;
      const mostlyIn = (tag) => {
        const tagged = (inner.match(new RegExp(`<${tag}>[\\s\\S]*?</${tag}>`, "g")) || []).map(stripTags).join("");
        return tagged.trim().length >= 0.8 * stripTags(inner).trim().length;
      };
      fontLines.push({
        text,
        xMin: t[1] === undefined ? undefined : parseInt(t[1], 10) / ZOOM,
        size: font.size,
        bold: BOLD_RE.test(font.family) || mostlyIn("b"),
        italic: ITALIC_RE.test(font.family) || mostlyIn("i"),
        mono: MONO_RE.test(font.family),
        family: wordFontName(font.family),
        color: font.color,
      });
    }

    const images = [];
    const imgRe = /<image\b[^>]*\btop="(-?\d+)"[^>]*\bleft="(-?\d+)"[^>]*\bwidth="(\d+)"[^>]*\bheight="(\d+)"/g;
    let im;
    while ((im = imgRe.exec(body))) {
      const [top, left, width, height] = im.slice(1, 5).map((v) => parseInt(v, 10) / ZOOM);
      images.push({ top, left, width, height });
    }

    pages[parseInt(m[1], 10) - 1] = { fontLines, images };
  }
  return pages;
}

/** Parses `pdftotext -bbox-layout` XHTML into per-page line boxes (points). */
function parseBboxLayout(html) {
  const pages = [];
  const pageRe = /<page\b[^>]*\bwidth="([\d.]+)"[^>]*\bheight="([\d.]+)"[^>]*>([\s\S]*?)<\/page>/g;
  let m;
  while ((m = pageRe.exec(html))) {
    const geomLines = [];
    const lineRe = /<line\b[^>]*\bxMin="([\d.]+)"[^>]*\byMin="([\d.]+)"[^>]*\bxMax="([\d.]+)"[^>]*\byMax="([\d.]+)"[^>]*>([\s\S]*?)<\/line>/g;
    let l;
    while ((l = lineRe.exec(m[3]))) {
      const words = [...l[5].matchAll(/<word\b[^>]*>([\s\S]*?)<\/word>/g)].map((w) => decodeEntities(w[1]));
      const text = words.join(" ").replace(/\s+/g, " ").trim();
      if (!text) continue;
      const [xMin, yMin, xMax, yMax] = l.slice(1, 5).map(parseFloat);
      geomLines.push({ text, xMin, yMin, xMax, yMax });
    }
    pages.push({ width: parseFloat(m[1]), height: parseFloat(m[2]), geomLines });
  }
  return pages;
}

/**
 * Returns { pages: [{ fontLines, images, geomLines, height }], warnings }, or
 * null when neither source could be read. `pages` has one entry per PDF page.
 */
function extractLayoutInfo(pdfPath, tmpDir) {
  const warnings = [];
  let fontPages = [];
  let geomPages = [];

  if (resolveTool("pdftohtml")) {
    const outRoot = path.join(tmpDir, "layout");
    const run = spawnSync(toolPath("pdftohtml"), ["-xml", "-q", "-nodrm", "-zoom", String(ZOOM), pdfPath, outRoot], {
      encoding: "utf8",
    });
    const xmlPath = `${outRoot}.xml`;
    if (run.status === 0 && fs.existsSync(xmlPath)) {
      fontPages = parseHtmlXml(fs.readFileSync(xmlPath, "utf8"));
    } else {
      warnings.push("pdftohtml failed; font-based detection disabled");
    }
  } else {
    warnings.push("pdftohtml not found; font-based detection disabled (install the full Poppler utilities)");
  }

  const bboxPath = path.join(tmpDir, "bbox.html");
  const bbox = spawnSync(toolPath("pdftotext"), ["-bbox-layout", pdfPath, bboxPath], { encoding: "utf8" });
  if (bbox.status === 0 && fs.existsSync(bboxPath)) {
    geomPages = parseBboxLayout(fs.readFileSync(bboxPath, "utf8"));
  } else {
    warnings.push("pdftotext -bbox-layout failed; image placement falls back to end-of-page");
  }

  const pageCount = Math.max(fontPages.length, geomPages.length);
  if (pageCount === 0) return { pages: [], warnings, usable: false };

  const pages = [];
  for (let i = 0; i < pageCount; i++) {
    const f = fontPages[i] || { fontLines: [], images: [] };
    const g = geomPages[i] || { width: null, height: null, geomLines: [] };
    pages.push({ fontLines: f.fontLines, images: f.images, geomLines: g.geomLines, width: g.width, height: g.height });
  }
  return { pages, warnings, usable: true };
}

module.exports = { extractLayoutInfo, parseHtmlXml, parseBboxLayout, wordFontName };
