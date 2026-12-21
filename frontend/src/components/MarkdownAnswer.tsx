import React from "react";

/** Render inline **bold** and `code` cleanly without dangerouslySetInnerHTML. */
function renderInline(text: string): React.ReactNode[] {
  const tokens = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return tokens.map((tok, i) => {
    if (tok.startsWith("**") && tok.endsWith("**") && tok.length > 4) {
      return <strong key={i} className="font-semibold text-slate-900">{tok.slice(2, -2)}</strong>;
    }
    if (tok.startsWith("`") && tok.endsWith("`") && tok.length > 2) {
      return (
        <code key={i} className="bg-slate-200/70 text-slate-800 px-1 py-0.5 rounded text-[11px] font-mono">
          {tok.slice(1, -1)}
        </code>
      );
    }
    return <React.Fragment key={i}>{tok}</React.Fragment>;
  });
}

function isSeparatorRow(line: string): boolean {
  return /^\|?[\s:\-|]+\|?$/.test(line.trim()) && line.includes("---");
}

function splitTableRow(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => c.trim());
}

/** Lightweight, XSS-safe Markdown renderer for Policy & Supplier Search answers. */
export default function MarkdownAnswer({ content }: { content: string }) {
  const lines = content.split(/\r?\n/);
  const blocks: React.ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const raw = lines[i];
    const line = raw.trim();

    if (!line) {
      i += 1;
      continue;
    }

    // Headings
    if (line.startsWith("### ")) {
      blocks.push(
        <h3 key={`h3-${i}`} className="text-xs font-semibold text-indigo-900 bg-indigo-50/80 border border-indigo-100 rounded px-2.5 py-1 mt-3 first:mt-0">
          {renderInline(line.slice(4))}
        </h3>
      );
      i += 1;
      continue;
    }
    if (line.startsWith("## ")) {
      blocks.push(
        <h2 key={`h2-${i}`} className="text-sm font-semibold text-slate-900 border-b border-slate-200 pb-1 mt-2 first:mt-0">
          {renderInline(line.slice(3))}
        </h2>
      );
      i += 1;
      continue;
    }
    if (line.startsWith("# ")) {
      blocks.push(
        <h1 key={`h1-${i}`} className="text-base font-semibold text-slate-900 mt-2 first:mt-0">
          {renderInline(line.slice(2))}
        </h1>
      );
      i += 1;
      continue;
    }

    // GFM Markdown Table
    if (line.includes("|") && i + 1 < lines.length && isSeparatorRow(lines[i + 1])) {
      const headers = splitTableRow(line);
      const sepCells = splitTableRow(lines[i + 1]);
      const alignRight = sepCells.map((s) => s.endsWith(":") && !s.startsWith(":"));
      i += 2;
      const bodyRows: string[][] = [];
      while (i < lines.length && lines[i].trim().includes("|") && !isSeparatorRow(lines[i])) {
        bodyRows.push(splitTableRow(lines[i]));
        i += 1;
      }
      blocks.push(
        <div key={`tbl-${i}`} className="overflow-x-auto my-2 rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-[11px]">
            <thead className="bg-slate-100 text-slate-700 border-b border-slate-200">
              <tr>
                {headers.map((h, ci) => (
                  <th
                    key={ci}
                    className={`px-2.5 py-1.5 font-semibold whitespace-nowrap ${alignRight[ci] ? "text-right" : "text-left"}`}
                  >
                    {renderInline(h)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {bodyRows.map((row, ri) => (
                <tr key={ri} className="hover:bg-slate-50">
                  {row.map((cell, ci) => (
                    <td
                      key={ci}
                      className={`px-2.5 py-1.5 ${alignRight[ci] ? "text-right tabular-nums" : "text-left"} ${ci === 1 ? "font-medium text-slate-900" : "text-slate-700"}`}
                    >
                      {renderInline(cell)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    // Bullet list
    if (line.startsWith("- ") || line.startsWith("* ")) {
      const items: string[] = [];
      while (i < lines.length) {
        const lt = lines[i].trim();
        if (lt.startsWith("- ") || lt.startsWith("* ")) {
          items.push(lt.slice(2));
          i += 1;
        } else {
          break;
        }
      }
      blocks.push(
        <ul key={`ul-${i}`} className="list-disc list-inside space-y-1 text-xs text-slate-700 pl-1">
          {items.map((it, idx) => (
            <li key={idx} className="leading-relaxed">{renderInline(it)}</li>
          ))}
        </ul>
      );
      continue;
    }

    // Regular paragraph
    const paraLines: string[] = [line];
    i += 1;
    while (i < lines.length) {
      const nl = lines[i].trim();
      if (!nl || nl.startsWith("#") || nl.startsWith("- ") || nl.startsWith("* ") || (nl.includes("|") && i + 1 < lines.length && isSeparatorRow(lines[i + 1]))) {
        break;
      }
      paraLines.push(nl);
      i += 1;
    }
    blocks.push(
      <p key={`p-${i}`} className="text-xs leading-relaxed text-slate-700">
        {renderInline(paraLines.join(" "))}
      </p>
    );
  }

  return <div className="space-y-2">{blocks}</div>;
}
