import type { ReactNode } from "react";

// DC-71: customer emails are written with **bold** and *italic* marks (backend
// `channels/rich_text.py`). Show them as the customer sees them instead of raw asterisks.
const MARK = /\*\*(?=\S)(.+?)(?<=\S)\*\*|(?<![*\w])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![*\w])/g;

export function RichText({ text }: { text: string }): ReactNode {
  const parts: ReactNode[] = [];
  let last = 0;
  for (const match of text.matchAll(MARK)) {
    const at = match.index ?? 0;
    if (at > last) parts.push(text.slice(last, at));
    parts.push(
      match[1] !== undefined ? (
        <strong key={at}>{match[1]}</strong>
      ) : (
        <em key={at}>{match[2]}</em>
      ),
    );
    last = at + match[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return <>{parts}</>;
}
