/**
 * The greeting of a code-built confirmation as it will be sent. Parking writes "Dear Customer,"
 * / "Kính gửi Quý khách,"; the send makes it "Dear <sender name> - <company>," (channels
 * `greeting.personal`). The request gives who that is (`greeting_name`), so the page can show
 * the same text before sending. Without a name, or when staff wrote their own greeting, the
 * text is left as it is.
 */
const GENERIC: [string, string][] = [
  ["Dear Customer,", "Dear"],
  ["Kính gửi Quý khách,", "Kính gửi"],
];

export function personalGreeting(body: string, who: string | null | undefined): string {
  const name = who?.trim();
  if (!name) return body;
  const text = body.trimStart();
  for (const [generic, opening] of GENERIC) {
    if (text.slice(0, generic.length).toLowerCase() === generic.toLowerCase()) {
      return `${opening} ${name},${text.slice(generic.length)}`;
    }
  }
  return body;
}

export function personalDrafts<T extends { body: string }>(drafts: T[], who: string | null | undefined): T[] {
  return who ? drafts.map((d) => ({ ...d, body: personalGreeting(d.body, who) })) : drafts;
}
