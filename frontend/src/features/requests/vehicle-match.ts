import { normalizePlate } from "@/lib/plate";
import type { Extracted, MessageRead } from "./types";

/**
 * Which of the customer's current vehicles a change is about (US-10 to US-12), worked out by
 * code from the customer's emails: the plates parked now and the space numbers (#87) written
 * in the newest email that writes any, plates first, else the owners' names (the ones the AI read, or, when it read none, holders'
 * names written in an email), counted only for an owner with one vehicle; else the sender's
 * own space when the sender is a member (not an administrator) with exactly one (DC-84). An
 * email may name several vehicles (cancel two spaces); the company's only vehicle needs no
 * naming. When none is found, the reply asks the customer.
 * Same rule as the backend's `channels/vehicle_questions.py`, which writes that question:
 * keep the two in step.
 */

type Row = {
  allocation_id: string;
  plate: string;
  member_name?: string | null;
  member_id?: string;
  space_number?: string | null;
};

type FoundBy = "plate" | "space" | "owner" | "sender" | "only";

export type VehicleMatch<T extends Row> = { rows: T[]; by: FoundBy | null };

export type SingleMatch<T extends Row> = { row: T; by: FoundBy } | { row: null; by: null };

/** Lower case, accents and đ removed, single spaces: "Trần  Văn Đức" → "tran van duc". */
export function plainName(text: string): string {
  return text
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .replace(/[đĐ]/g, "d")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

function containsWords(text: string, words: string): boolean {
  return words !== "" && ` ${text} `.includes(` ${words} `);
}

/** The plates the AI read for the request: on a Change vehicle, the new vehicles. */
export function readPlates(extracted: Extracted | null): Set<string> {
  return new Set(
    [extracted?.plate, ...(extracted?.vehicles ?? []).map((v) => v.plate)]
      .map((p) => p?.normalized)
      .filter((p): p is string => !!p),
  );
}

/**
 * A space number as a customer writes it: case, spaces, dots and dashes aside ("C1-02",
 * "c1 02", "C102"), never inside a longer word or plate. Null for a number too plain to look
 * for (it needs a letter and a digit, three characters at least).
 */
function spacePattern(number: string | null | undefined): RegExp | null {
  const parts = (number ?? "").match(/[A-Za-z0-9]+/g) ?? [];
  const joined = parts.join("");
  if (joined.length < 3 || !/[A-Za-z]/.test(joined) || !/\d/.test(joined)) return null;
  // The parts are letters and digits only, so nothing in them needs escaping.
  const body = parts.join(String.raw`[\s._/-]*`);
  return new RegExp(`(?<![A-Za-z0-9])${body}(?![A-Za-z0-9])`, "i");
}

/**
 * The rows whose space number the text writes, in the order written. Two numbers that differ
 * only by a dash ("B01-S0001" and "B01-S-0001") match the same words: the one written exactly
 * as in the text wins, and with none written exactly, neither is taken.
 */
function spacesNamed<T extends Row>(text: string, rows: T[]): T[] {
  const at = new Map<number, { written: string; r: T }[]>();
  for (const r of rows) {
    const match = spacePattern(r.space_number)?.exec(text);
    if (match) at.set(match.index, [...(at.get(match.index) ?? []), { written: match[0], r }]);
  }
  return [...at.keys()]
    .sort((a, b) => a - b)
    .flatMap((start) => {
      let found = at.get(start) ?? [];
      if (found.length > 1) {
        found = found.filter(({ written, r }) => written.toLowerCase() === (r.space_number ?? "").toLowerCase());
      }
      return found.length === 1 ? [found[0].r] : [];
    });
}

export function matchVehicles<T extends Row>(
  rows: T[],
  messages: MessageRead[],
  extracted: Extracted | null,
  /** Change vehicle: the plates the AI read are the new vehicles, never the ones replaced. */
  newPlateRead = false,
  /** The sender when they are a member, not an administrator: their one space is meant. */
  memberSenderId: string | null = null,
): VehicleMatch<T> {
  if (rows.length === 1) return { rows: [rows[0]], by: "only" };
  // The customer's emails, newest first: a reply naming the vehicles wins.
  const texts = messages
    .filter((m) => m.direction === "in" && m.has_text)
    .reverse()
    .map((m) => m.body_new ?? m.body_text);
  const newPlates = newPlateRead ? readPlates(extracted) : new Set<string>();

  for (const text of texts) {
    // Plates are compared without spaces, dots and dashes, as Directory stores them.
    const flat = normalizePlate(text).replace(/[^A-Z0-9]/g, "");
    const hits = rows
      .map((r) => ({ r, plate: normalizePlate(r.plate) }))
      .filter(({ plate }) => !newPlates.has(plate) && plate.length >= 6 && flat.includes(plate))
      .sort((a, b) => flat.indexOf(a.plate) - flat.indexOf(b.plate))
      .map(({ r }) => r);
    const spaces = spacesNamed(
      text,
      rows.filter((r) => !hits.includes(r)),
    );
    if (hits.length > 0) return { rows: [...hits, ...spaces], by: "plate" };
    if (spaces.length > 0) return { rows: spaces, by: "space" };
  }

  const owners = [extracted?.vehicle_owner, ...(extracted?.vehicles ?? []).map((v) => v.vehicle_owner)]
    .filter((o): o is string => !!o)
    .map(plainName);
  const plainTexts = owners.length > 0 ? [] : texts.map(plainName);
  const byOwner = new Map<string, T[]>();
  for (const r of rows) {
    const name = plainName(r.member_name ?? "");
    if (!name) continue;
    const named =
      owners.some((o) => o === name || containsWords(name, o) || containsWords(o, name)) ||
      plainTexts.some((t) => containsWords(t, name));
    if (named) byOwner.set(name, [...(byOwner.get(name) ?? []), r]);
  }
  const found = [...byOwner.values()].filter((held) => held.length === 1).map((held) => held[0]);
  if (found.length > 0) return { rows: found, by: "owner" };
  // Only an email that names no one means the sender's own space.
  const own = memberSenderId && byOwner.size === 0 ? rows.filter((r) => r.member_id === memberSenderId) : [];
  return own.length === 1 ? { rows: own, by: "sender" } : { rows: [], by: null };
}

/**
 * The company's Directory vehicles the newest email that writes any names by plate, that hold
 * no space now (none of `rows`), in the order written (DC-53). Cancel and Adjust space only:
 * the reply then says that plate has no space instead of asking which vehicle again. Same
 * rule as the backend's `vehicle_questions.named_without_space`.
 */
export function namedWithoutSpace<V extends { plate: string; plate_raw: string }>(
  owned: V[],
  rows: Row[],
  messages: MessageRead[],
): V[] {
  const parked = new Set(rows.map((r) => normalizePlate(r.plate)));
  const candidates = owned.filter((v) => !parked.has(v.plate) && v.plate.length >= 6);
  const texts = messages
    .filter((m) => m.direction === "in" && m.has_text)
    .reverse()
    .map((m) => m.body_new ?? m.body_text);
  for (const text of texts) {
    const flat = normalizePlate(text).replace(/[^A-Z0-9]/g, "");
    const hits = candidates.filter((v) => flat.includes(v.plate)).sort((a, b) => flat.indexOf(a.plate) - flat.indexOf(b.plate));
    if (hits.length > 0) return hits;
  }
  return [];
}

/** The one vehicle the emails name, or none when they name none or several. */
export function matchVehicle<T extends Row>(
  rows: T[],
  messages: MessageRead[],
  extracted: Extracted | null,
  newPlateRead = false,
): SingleMatch<T> {
  const found = matchVehicles(rows, messages, extracted, newPlateRead);
  return found.rows.length === 1 && found.by ? { row: found.rows[0], by: found.by } : { row: null, by: null };
}
