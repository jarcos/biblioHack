import type { CSSProperties, ReactElement } from "react";

import { printedTitle } from "@/lib/title";

/**
 * Cover — procedural typographic book cover, used whenever a record has no
 * scanned cover image (most of the mirror).
 *
 * Port of the design handoff's `Cover.dc.html`: instead of a repeated
 * placeholder icon, we compose a cloth jacket. A stable hash of
 * `title|author` picks one of ten cloth palettes and one of three layouts
 * — framed / banded / classic — so every book is recognisable at a glance
 * and a shelf of fallbacks still breathes.
 *
 * Every measure is a share of the cover's width (`cqi`), because the same jacket
 * is drawn 44 px wide in the search results and 280 px wide on a record's page.
 * The title takes the largest letter with which it fits whole.
 *
 * Colors are intentionally literal hex (cloth dyes, not UI tokens): the
 * jackets read the same in light and dark themes, like real books do.
 * Deterministic and hook-free, so it server-renders in Astro islands
 * without hydration cost.
 */

interface Props {
  title: string;
  author?: string | undefined;
  /** width/height aspect ratio; the design's default is 0.66 (≈ trade paperback). */
  ratio?: number;
  className?: string;
}

interface Palette {
  bg: string;
  spine: string;
  rule: string;
  text: string;
}

const PALETTES: readonly Palette[] = [
  { bg: "#2C4A3A", spine: "#1F382C", rule: "#7FA98E", text: "#F0E9D6" },
  { bg: "#6E2C2C", spine: "#521F1F", rule: "#C79A8E", text: "#F1E4DA" },
  { bg: "#26384F", spine: "#1B2A3D", rule: "#8CA2BC", text: "#E9EDF3" },
  { bg: "#8A5A18", spine: "#684310", rule: "#D8B57E", text: "#F5EAD4" },
  { bg: "#48304E", spine: "#35233A", rule: "#B296BB", text: "#EEE5F0" },
  { bg: "#39404A", spine: "#2A3038", rule: "#9AA4B0", text: "#EBEDF0" },
  { bg: "#1F4A46", spine: "#153733", rule: "#7FB4AD", text: "#E6F0ED" },
  { bg: "#8A492A", spine: "#69381F", rule: "#D6A585", text: "#F4E7DC" },
  { bg: "#5A5326", spine: "#423D1A", rule: "#BFB77E", text: "#F1ECD6" },
  { bg: "#3A2C22", spine: "#2A2019", rule: "#B79A86", text: "#EFE3D7" },
];

/** Deterministic 31-bit string hash (same as the design prototype). */
function hash(s: string): number {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) & 0x7fffffff;
  return h;
}

/** Widths of the average letter, in em: Spectral semibold, and Plex Sans in spaced capitals. */
const TITLE_LETTER = 0.56;
const AUTHOR_LETTER = 0.8;
const LINE = 1.14;
const TITLE_SIZES = { max: 14, min: 6 };
const AUTHOR_SIZES = { max: 7, min: 4.5 };

/** How many lines `text` takes when each holds `letters`; Infinity if a word doesn't fit. */
function linesOf(text: string, letters: number): number {
  let lines = 1;
  let used = 0;
  for (const word of text.split(/\s+/)) {
    if (word.length > letters) return Infinity;
    const next = used === 0 ? word.length : used + 1 + word.length;
    if (next > letters) {
      lines += 1;
      used = word.length;
    } else {
      used = next;
    }
  }
  return lines;
}

/** The largest letter, in cqi, with which `text` fits in a box of `width` × `height` cqi. */
function fit(
  text: string,
  box: { width: number; height: number },
  sizes: { max: number; min: number },
  letter: number,
): CSSProperties {
  let size = sizes.max;
  const fits = (): boolean =>
    linesOf(text, box.width / (size * letter)) * size * LINE <= box.height;
  while (size > sizes.min && !fits()) size -= 0.5;
  return {
    fontSize: `${size}cqi`,
    lineHeight: LINE,
    // Only what doesn't fit even in the smallest letter is cut.
    overflowWrap: "anywhere",
    display: "-webkit-box",
    WebkitLineClamp: Math.max(1, Math.floor(box.height / (size * LINE))),
    WebkitBoxOrient: "vertical",
    overflow: "hidden",
    flexShrink: 0,
  };
}

export function Cover({ title, author, ratio = 0.66, className }: Props): ReactElement {
  const safeTitle = printedTitle(title) || "Sin título";
  const safeAuthor = author ?? "Autor desconocido";
  const h = hash(`${title || safeTitle}|${safeAuthor}`);
  const p = PALETTES[h % PALETTES.length] as Palette;
  const variant = Math.floor(h / 7) % 3;
  const shelfmark = `${(h % 900) + 100}.${(Math.floor(h / 13) % 90) + 10}`;
  // «Beckett, Samuel (1906-1989)»: the dates don't go on a cover.
  const printedAuthor = safeAuthor.replace(/\s*\(.*$/, "") || safeAuthor;

  // The framed layout loses some width to its frame.
  const width = variant === 0 ? 62 : 73;
  const titleStyle: CSSProperties = {
    ...fit(safeTitle, { width, height: 100 / ratio - 73 }, TITLE_SIZES, TITLE_LETTER),
    fontWeight: 600,
    letterSpacing: "-.01em",
  };
  const authorStyle: CSSProperties = {
    ...fit(printedAuthor, { width, height: 17 }, AUTHOR_SIZES, AUTHOR_LETTER),
    fontFamily: "'IBM Plex Sans', sans-serif",
    letterSpacing: ".1em",
    textTransform: "uppercase",
    opacity: 0.82,
  };
  const labelStyle: CSSProperties = {
    fontFamily: "'IBM Plex Mono', monospace",
    fontSize: "4cqi",
    lineHeight: 1.5,
    letterSpacing: ".2em",
    whiteSpace: "nowrap",
    opacity: 0.6,
  };

  return (
    <div
      className={className}
      style={{
        containerType: "inline-size",
        position: "relative",
        width: "100%",
        aspectRatio: String(ratio),
        borderRadius: "3px 5px 5px 3px",
        overflow: "hidden",
      }}
      role="img"
      aria-label={`${safeTitle} — ${safeAuthor}`}
    >
      <div
        style={{
          position: "absolute",
          inset: 0,
          background: p.bg,
          boxShadow: `inset 3cqi 0 0 ${p.spine}, inset 3.5cqi 0 3cqi -2cqi rgba(0,0,0,.45), inset 0 0 0 1px rgba(0,0,0,.12)`,
          fontFamily: "'Spectral', Georgia, serif",
          color: p.text,
          display: "flex",
          flexDirection: "column",
        }}
      >
        <div
          style={{
            position: "absolute",
            inset: 0,
            background:
              "radial-gradient(120% 90% at 80% 0%, rgba(255,255,255,.10), rgba(0,0,0,.16))",
            pointerEvents: "none",
          }}
        />

        {variant === 0 && (
          /* Framed — centred title inside a hairline frame */
          <div
            style={{
              position: "relative",
              flex: 1,
              margin: "12cqi 10cqi 12cqi 14cqi",
              border: `1px solid ${p.rule}`,
              borderRadius: "2px",
              display: "flex",
              flexDirection: "column",
              justifyContent: "center",
              alignItems: "center",
              textAlign: "center",
              gap: "5cqi",
            }}
          >
            <div style={labelStyle}>BIBLIOHACK</div>
            <div style={{ ...titleStyle, width: `${width}cqi` }}>{safeTitle}</div>
            <div style={{ width: "12cqi", height: "1px", flexShrink: 0, background: p.rule }} />
            <div style={{ ...authorStyle, width: `${width}cqi` }}>{printedAuthor}</div>
          </div>
        )}

        {variant === 1 && (
          /* Banded — spine-color title band across the top */
          <div
            style={{
              position: "relative",
              flex: 1,
              display: "flex",
              flexDirection: "column",
              justifyContent: "space-between",
              paddingLeft: "3cqi",
            }}
          >
            <div
              style={{
                background: p.spine,
                padding: "14cqi 10cqi 12cqi 14cqi",
                display: "flex",
                flexDirection: "column",
                gap: "4cqi",
                boxShadow: "0 1px 0 rgba(255,255,255,.08)",
              }}
            >
              <div style={labelStyle}>ESPEJO · RBPA</div>
              <div style={titleStyle}>{safeTitle}</div>
            </div>
            <div style={{ ...authorStyle, margin: "0 10cqi 10cqi 14cqi" }}>{printedAuthor}</div>
          </div>
        )}

        {variant === 2 && (
          /* Classic — shelfmark, top-aligned title, rule + dot ornament */
          <div
            style={{
              position: "relative",
              flex: 1,
              display: "flex",
              flexDirection: "column",
              padding: "14cqi 10cqi 10cqi 17cqi",
            }}
          >
            <div style={{ ...labelStyle, marginBottom: "5cqi" }}>N.º {shelfmark}</div>
            <div style={titleStyle}>{safeTitle}</div>
            <div
              style={{ display: "flex", alignItems: "center", gap: "4cqi", margin: "6cqi 0 auto" }}
            >
              <div style={{ width: "14cqi", height: "1px", background: p.rule }} />
              <div
                style={{ width: "2cqi", height: "2cqi", borderRadius: "50%", background: p.rule }}
              />
            </div>
            <div style={authorStyle}>{printedAuthor}</div>
          </div>
        )}
      </div>
    </div>
  );
}

export default Cover;
