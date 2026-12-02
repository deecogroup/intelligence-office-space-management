"use client";

import { Alert, Input, Segmented } from "antd";
import { formatPlate } from "@/lib/plate";
import type {
  ApprovalCheck,
  NewVehicleSuggestion,
  RegisteredPlate,
} from "./types";

/** Shared by the one-vehicle and the approve-all screens. */

export const VEHICLE_NAMES = { car: "Car", scooter: "Scooter" } as const;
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

export function newKey() {
  return `approve-${crypto.randomUUID()}`;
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
        <b>New vehicle: {formatPlate(suggestion.plate)}</b>
        {!suggestion.plate_verified && (
          <span className="sr-flag sr-tone-amber">
            Not a Vietnamese plate format: check it
          </span>
        )}
      </p>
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
        Approving adds it to {company ?? "the company"} in Ops Hub, for the
        sender.
      </span>
    </div>
  );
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
            {VEHICLE_NAMES[registered.vehicle_type]}
            {registered.brand_model ? ` · ${registered.brand_model}` : ""}
          </dd>
        </dl>
      }
    />
  );
}
