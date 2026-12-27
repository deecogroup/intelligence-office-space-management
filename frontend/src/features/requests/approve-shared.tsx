"use client";

import { Alert, Input, Segmented } from "antd";
import { formatPlate, isBicycle } from "@/lib/plate";
import type {
  ApprovalCheck,
  NewVehicleSuggestion,
  RegisteredPlate,
} from "./types";

/** Shared by the one-vehicle and the approve-all screens. */

export const VEHICLE_NAMES = { car: "Car", scooter: "Scooter" } as const;
/** What the vehicle is: a bicycle takes a scooter space, so its type says "scooter". */
export const vehicleName = (type: "car" | "scooter", plate: string | null | undefined) =>
  isBicycle(plate) ? "Bicycle" : VEHICLE_NAMES[type];
export const FIRST_MONTH = {
  full: "Full month (starts before the 15th)",
  half: "Half month (starts on or after the 15th)",
} as const;
const MARKS: Record<"ok" | "block", string> = {
  ok: "✓",
  block: "✗",
};

/** The mark in front of a check: a sign, the warning triangle for a check staff must
 * confirm, or the circled "i" for a note. */
export function CheckMark({ level }: { level: ApprovalCheck["level"] }) {
  return (
    <span aria-hidden className="ap-check-mark">
      {level === "confirm" ? (
        <svg viewBox="0 0 16 16" width="15" height="15" focusable="false">
          <path
            d="M8 1.75 15 14.25H1Z"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinejoin="round"
          />
          <path
            d="M8 6v4"
            stroke="currentColor"
            strokeWidth="1.6"
            strokeLinecap="round"
          />
          <circle cx="8" cy="12" r="0.95" fill="currentColor" />
        </svg>
      ) : level === "note" ? (
        <svg viewBox="0 0 16 16" width="14" height="14" focusable="false">
          <circle
            cx="8"
            cy="8"
            r="7"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
          />
          <circle cx="8" cy="4.75" r="1" fill="currentColor" />
          <path
            d="M8 7v4.5"
            stroke="currentColor"
            strokeWidth="1.6"
            strokeLinecap="round"
          />
        </svg>
      ) : (
        MARKS[level]
      )}
    </span>
  );
}

/** The plate is new: the vehicle approving adds to the company in Ops Hub, from the email. */
export function NewVehicleBox({
  suggestion,
  company,
  vehicleType,
  model,
  onType,
  onModel,
}: {
  suggestion: NewVehicleSuggestion;
  company: string | null;
  vehicleType: "car" | "scooter" | null;
  model: string;
  onType: (type: "car" | "scooter") => void;
  onModel: (model: string) => void;
}) {
  return (
    <div className="ap-newveh" role="group" aria-label="New vehicle">
      <p className="ap-newveh-head">
        <b>
          New {isBicycle(suggestion.plate) ? "bicycle" : "vehicle"}:{" "}
          {formatPlate(suggestion.plate)}
        </b>
        {!suggestion.plate_verified && (
          <span className="sr-flag sr-tone-amber">
            Not a Vietnamese plate format: check it
          </span>
        )}
      </p>
      {/* A bicycle always takes a scooter space: there is no type to choose. */}
      {!isBicycle(suggestion.plate) && (
        <Segmented
          aria-label="Car or scooter"
          size="small"
          value={vehicleType ?? undefined}
          onChange={(v) => onType(v as "car" | "scooter")}
          options={[
            { label: VEHICLE_NAMES.car, value: "car" },
            { label: VEHICLE_NAMES.scooter, value: "scooter" },
          ]}
        />
      )}
      <Input
        aria-label="Brand and model"
        size="small"
        className="ap-newveh-model"
        placeholder="Brand and model"
        value={model}
        maxLength={200}
        onChange={(e) => onModel(e.target.value)}
      />
      <span className="sr-note">
        Approving adds it to {company ?? "the company"} in Ops Hub, for{" "}
        {suggestion.owner_name ?? "its owner, once the owner is known"}
        .
      </span>
    </div>
  );
}

/** Whose the vehicle is: the owner it is (or will be) registered to in Ops Hub, also
 * written in the confirmation. By name only: the owner's email is not asked for (DC-41). */
export function OwnerLine({
  name,
  warning,
}: {
  name: string | null | undefined;
  /** The owner check's text when it blocks: why the owner is not known. */
  warning?: string;
}) {
  const known = Boolean(name);
  const who = name;
  // A line like the checks: ✓ and the owner, or ✗ and why the owner is not known.
  return (
    <ul className="ap-checks ap-owner">
      <li className={known ? "ap-check-ok" : "ap-check-block"}>
        <CheckMark level={known ? "ok" : "block"} />
        <span>
          {known
            ? `Owner: ${who}`
            : (warning ?? "Owner: not known. The email does not name the owner.")}
          {!known && (
            <span className="sr-visually-hidden"> (blocks approval)</span>
          )}
        </span>
      </li>
    </ul>
  );
}

/** Why the owner is not known: the text of the blocking owner check, if any. */
export function ownerWarning(checks: ApprovalCheck[]): string | undefined {
  return checks.find((c) => c.key === "owner" && c.level === "block")?.text;
}

/** The plate is already in Ops Hub: whose vehicle it is, to compare with the email. */
export function RegisteredBox({ registered }: { registered: RegisteredPlate }) {
  return (
    <Alert
      className="ap-under"
      type={registered.same_company ? "info" : "warning"}
      showIcon
      title={
        registered.same_company
          ? `${formatPlate(registered.plate)} is already in Ops Hub`
          : `${formatPlate(registered.plate)} is already registered to another company`
      }
      description={
        <dl className="ap-reg">
          <dt>Owner</dt>
          <dd>
            {registered.member_name} · {registered.company_name}
          </dd>
          <dt>Vehicle</dt>
          <dd>
            {vehicleName(registered.vehicle_type, registered.plate)}
            {registered.brand_model ? ` · ${registered.brand_model}` : ""}
          </dd>
        </dl>
      }
    />
  );
}
