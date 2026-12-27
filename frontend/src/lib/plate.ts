/**
 * How the staff app shows a licence plate (#60).
 *
 * Directory stores plates normalised for matching (`54AB16975`, backend
 * `directory.service.normalize_plate`) and keeps what staff typed (`plate_raw`). For display,
 * a plate in the Vietnamese format (`check_plate_format`, spec #23) is written the usual way:
 * province and series, a dash, then the number, with a dot before the last two of five digits
 * (`54AB-169.75`, `51A-123.45`, `30A-1234`). Any other plate (for example one staff confirmed
 * as unusual) is shown as given, so nothing is guessed.
 */

// Same as the backend's `_PLATE_SEPARATORS` and `_PLATE_FORMAT`: keep them in step.
const SEPARATORS = /[\s._\-‐-―−]/g;
// The series' second character is optional and taken only when needed, so the number gets five
// digits where it can: `51A12345` is `51A-123.45` (current plates), not `51A1-2345`.
const FORMAT = /^(\d{2}[A-Z][A-Z0-9]??)(\d{4,5})$/;

/** Upper-case without spaces, dots and dashes, like the stored plate. */
export function normalizePlate(plate: string): string {
  return plate.toUpperCase().replace(SEPARATORS, "");
}

// The reference code gives a bicycle in place of a plate (backend `bicycle_reference`).
const BICYCLE = /^BIKE([0-9A-F]{6})$/;

/** Whether a "plate" is a bicycle's reference: the vehicle is a bicycle, saved as a scooter. */
export function isBicycle(plate: string | null | undefined): boolean {
  return !!plate && BICYCLE.test(normalizePlate(plate));
}

/** `54AB16975` or `54ab 169.75` → `54AB-169.75`; anything not in the format comes back as given. */
export function formatPlate(plate: string): string;
export function formatPlate(plate: string | null | undefined): string | null | undefined;
export function formatPlate(plate: string | null | undefined): string | null | undefined {
  if (!plate) return plate;
  const bicycle = BICYCLE.exec(normalizePlate(plate));
  if (bicycle) return `BIKE-${bicycle[1]}`;
  const match = FORMAT.exec(normalizePlate(plate));
  if (!match) return plate;
  const [, series, digits] = match;
  const number = digits.length === 5 ? `${digits.slice(0, 3)}.${digits.slice(3)}` : digits;
  return `${series}-${number}`;
}
