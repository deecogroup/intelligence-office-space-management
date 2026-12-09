"use client";

import { Alert, App, Button, Drawer, Dropdown, Empty, Form, Input, InputNumber, Radio, Table, Upload } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Chip, SectionHeader } from "@/components/ops";
import { formatVnd } from "@/features/billing/types";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { type DrawMode, FloorPlanEditor } from "./floor-plan-editor";
import { LeasesDrawer } from "./leases-drawer";
import { RoomDrawer } from "./room-drawer";
import {
  type Floor,
  fetchPlanUrl,
  floorHref,
  type Outline,
  PLAN_ACCEPT,
  PLAN_MAX_BYTES,
  plural,
  ROOM_KIND_NAMES,
  type DetectRoomsResult,
  KIND_HINT_NAMES,
  occupancyText,
  type Room,
  type RoomSuggestion,
  type SeatRule,
  uploadPlan,
} from "./types";

/**
 * Office spaces (DC-75), Admin > Office spaces. Without `?floor=` it lists the floors; with
 * it, it shows that floor's plan with its rooms, where staff draw a room and fill in its
 * details. Floors and rooms belong to BeBee, so the Ops Hub company picker does not filter them.
 */
export function OfficeSpacesPage() {
  const floorId = useSearchParams().get("floor");
  return floorId ? <FloorPage key={floorId} floorId={floorId} /> : <FloorsPage />;
}

function FloorsPage() {
  const { message, modal } = App.useApp();
  const [tenantId] = useDevTenant();
  const [floors, setFloors] = useState<Floor[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [floorForm, setFloorForm] = useState<Floor | "new" | null>(null);

  const fetchFloors = useCallback(() => {
    return tenantRequest<Floor[]>(tenantId, "/v1/offices/floors")
      .then(setFloors)
      .catch(() => message.error("Could not load the floors."))
      .finally(() => setLoading(false));
  }, [tenantId, message]);

  useEffect(() => {
    void fetchFloors();
  }, [fetchFloors]);

  function reload() {
    setLoading(true);
    void fetchFloors();
  }

  function deleteFloor(target: Floor) {
    modal.confirm({
      title: `Delete floor “${target.name}”?`,
      content: "Use this for a floor added by mistake. Its plan image is deleted too.",
      okText: "Delete floor",
      okButtonProps: { danger: true },
      cancelText: "Cancel",
      onOk: async () => {
        try {
          await tenantRequest(tenantId, `/v1/offices/floors/${target.id}`, "DELETE");
          message.success(`${target.name} deleted.`);
          reload();
        } catch (error) {
          message.error(errorMessage(error, "Could not delete the floor. Please try again."));
        }
      },
    });
  }

  const columns: TableColumnsType<Floor> = [
    {
      title: "Floor",
      dataIndex: "name",
      render: (name: string, f) => (
        <Link href={floorHref(f.id)} title={`Open the plan of ${name}`}>
          <strong>{name}</strong>
        </Link>
      ),
    },
    { title: "Rooms", dataIndex: "room_count", width: 100, align: "right" },
    {
      title: "Plan",
      key: "plan",
      width: 200,
      render: (_, f) =>
        !f.plan ? (
          <Chip tone="warn">No plan yet</Chip>
        ) : f.rooms_to_check ? (
          <Chip tone="warn" title="A new plan was uploaded; check these rooms' outlines">
            {plural(f.rooms_to_check, "outline")} to check
          </Chip>
        ) : (
          <Chip tone="info">Uploaded</Chip>
        ),
    },
    {
      title: "Status",
      dataIndex: "status",
      width: 110,
      render: (status: Floor["status"]) =>
        status === "active" ? <Chip tone="active">Active</Chip> : <Chip tone="inactive">Inactive</Chip>,
    },
    {
      title: "",
      key: "actions",
      width: 110,
      render: (_, f) => (
        <Dropdown
          trigger={["click"]}
          menu={{
            items: [
              { key: "edit", label: "Edit floor" },
              {
                key: "delete",
                label: f.room_count ? "Delete floor (only when it has no rooms)" : "Delete floor",
                danger: true,
                disabled: f.room_count > 0,
              },
            ],
            onClick: ({ key }) => (key === "edit" ? setFloorForm(f) : deleteFloor(f)),
          }}
        >
          <Button size="small">Actions ▾</Button>
        </Dropdown>
      ),
    },
  ];

  return (
    <>
      <SectionHeader
        title="Office spaces"
        lead="Floors of the building. Open a floor to upload its plan and mark its private offices and cowork rooms."
        addLabel="Add floor"
        onAdd={() => setFloorForm("new")}
      />
      <div className="list-card">
        <div className="list-card-head">
          <span>{floors ? plural(floors.length, "floor") : "Floors"}</span>
        </div>
        <Table<Floor>
          rowKey="id"
          columns={columns}
          dataSource={floors ?? []}
          loading={loading}
          pagination={false}
          locale={{ emptyText: <Empty description="No floors yet. Add the first one." /> }}
        />
      </div>
      <FloorDrawer
        key={floorForm === null || floorForm === "new" ? "new" : floorForm.id}
        tenantId={tenantId}
        open={floorForm !== null}
        floor={floorForm === "new" ? null : floorForm}
        onClose={() => setFloorForm(null)}
        onSaved={() => {
          setFloorForm(null);
          reload();
        }}
      />
    </>
  );
}

type FloorValues = { name: string; sort_order: number; active: boolean };

function FloorDrawer({
  tenantId,
  open,
  floor,
  onClose,
  onSaved,
}: {
  tenantId: string;
  open: boolean;
  floor: Floor | null;
  onClose: () => void;
  onSaved: (floor: Floor) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<FloorValues>();
  const [saving, setSaving] = useState(false);

  async function save(values: FloorValues) {
    setSaving(true);
    const body = { name: values.name.trim(), sort_order: values.sort_order ?? 0 };
    try {
      const saved = floor
        ? await tenantRequest<Floor>(tenantId, `/v1/offices/floors/${floor.id}`, "PATCH", {
            ...body,
            status: values.active ? "active" : "inactive",
          })
        : await tenantRequest<Floor>(tenantId, "/v1/offices/floors", "POST", body);
      message.success(floor ? `${saved.name} saved.` : `${saved.name} added. Upload its plan next.`);
      onSaved(saved);
    } catch (error) {
      form.setFields([{ name: "name", errors: [errorMessage(error, "Could not save the floor. Please try again.")] }]);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Drawer
      title={floor ? `Edit floor ${floor.name}` : "Add floor"}
      open={open}
      onClose={onClose}
      size={460}
      destroyOnHidden
      footer={
        <div className="spaces-drawer-footer">
          <Button onClick={onClose}>Cancel</Button>
          <Button type="primary" loading={saving} onClick={() => form.submit()}>
            {floor ? "Save floor" : "Add floor"}
          </Button>
        </div>
      }
    >
      <Form
        form={form}
        layout="vertical"
        onFinish={save}
        initialValues={
          floor ? { name: floor.name, sort_order: floor.sort_order, active: floor.status === "active" } : { sort_order: 0 }
        }
      >
        <Form.Item name="name" label="Floor name" rules={[{ required: true, whitespace: true, message: "Enter the floor name" }]}>
          <Input maxLength={60} placeholder="For example Floor 3" autoFocus />
        </Form.Item>
        <Form.Item name="sort_order" label="Order in the list" extra="Floors are listed from the lowest number.">
          <InputNumber min={-1000} max={1000} precision={0} style={{ width: 120 }} />
        </Form.Item>
        {floor && (
          <Form.Item name="active" label="Status">
            <Radio.Group
              optionType="button"
              options={[
                { value: true, label: "Active" },
                { value: false, label: "Inactive" },
              ]}
            />
          </Form.Item>
        )}
      </Form>
    </Drawer>
  );
}

/** An AI suggestion on the page, with a key so it can be selected and discarded. */
type Suggestion = RoomSuggestion & { key: string };

/** What a finished shape on the plan is for: a new room, or a room's new outline. */
type Drawing = { mode: Exclude<DrawMode, "view">; room: Room | null };

function FloorPage({ floorId }: { floorId: string }) {
  const { message, modal } = App.useApp();
  const [tenantId] = useDevTenant();
  const [floor, setFloor] = useState<Floor | null>(null);
  const [rooms, setRooms] = useState<Room[]>([]);
  const [failed, setFailed] = useState(false);
  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [drawing, setDrawing] = useState<Drawing | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  // The room drawer: a room to edit, a new room with the outline just drawn, or one started
  // from an AI suggestion.
  const [roomForm, setRoomForm] = useState<{
    room: Room | null;
    outline: Outline | null;
    suggestion?: Suggestion | null;
  } | null>(null);
  // DC-76: the AI suggestions for this plan; nothing is saved until staff keep one.
  const [suggestions, setSuggestions] = useState<Suggestion[] | null>(null);
  const [selectedSuggestion, setSelectedSuggestion] = useState<string | null>(null);
  const [detecting, setDetecting] = useState(false);
  const [detectError, setDetectError] = useState<string | null>(null);
  // DC-77: the room whose leases are open.
  const [leasesOf, setLeasesOf] = useState<Room | null>(null);
  // OFFICES_M2_PER_SEAT, to suggest a room's seats from its area.
  const [m2PerSeat, setM2PerSeat] = useState<number | null>(null);

  useEffect(() => {
    tenantRequest<SeatRule>(tenantId, "/v1/offices/seat-rule")
      .then((rule) => setM2PerSeat(Number(rule.m2_per_seat)))
      .catch(() => setM2PerSeat(null));
  }, [tenantId]);

  const load = useCallback(() => {
    return Promise.all([
      tenantRequest<Floor>(tenantId, `/v1/offices/floors/${floorId}`),
      tenantRequest<Room[]>(tenantId, `/v1/offices/floors/${floorId}/rooms`),
    ])
      .then(([f, r]) => {
        setFloor(f);
        setRooms(r);
      })
      .catch(() => setFailed(true));
  }, [tenantId, floorId]);

  useEffect(() => {
    void load();
  }, [load]);

  // The plan is fetched again whenever a new one is uploaded (its time changes).
  const planStamp = floor?.plan?.uploaded_at;
  useEffect(() => {
    if (!planStamp) return;
    let url: string | null = null;
    let live = true;
    fetchPlanUrl(tenantId, floorId)
      .then((u) => {
        url = u;
        if (live) setImageUrl(u);
        else URL.revokeObjectURL(u);
      })
      .catch(() => message.error("Could not load the plan image."));
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [tenantId, floorId, planStamp, message]);

  async function upload(file: File) {
    if (file.size > PLAN_MAX_BYTES) {
      message.error("The plan image can be at most 10 MB.");
      return;
    }
    setUploading(true);
    try {
      const saved = await uploadPlan(tenantId, floorId, file);
      setFloor(saved);
      // Suggestions were read from the old plan.
      setSuggestions(null);
      setDetectError(null);
      message.success(
        saved.rooms_to_check
          ? `Plan replaced. Check the outlines of ${plural(saved.rooms_to_check, "room")}.`
          : "Plan uploaded. Draw the rooms on it next.",
      );
      void load();
    } catch (error) {
      message.error(errorMessage(error, "Could not upload the plan. Please try again."));
    } finally {
      setUploading(false);
    }
  }

  async function onShape(outline: Outline) {
    const target = drawing?.room ?? null;
    setDrawing(null);
    if (!target) {
      setRoomForm({ room: null, outline });
      return;
    }
    try {
      await tenantRequest<Room>(tenantId, `/v1/offices/rooms/${target.id}`, "PATCH", { outline });
      message.success(`Outline of ${target.name} saved.`);
      void load();
    } catch (error) {
      message.error(errorMessage(error, "Could not save the outline. Please try again."));
    }
  }

  async function detect() {
    setDetecting(true);
    setDetectError(null);
    setSelectedSuggestion(null);
    try {
      const result = await tenantRequest<DetectRoomsResult>(
        tenantId,
        `/v1/offices/floors/${floorId}/detect-rooms`,
        "POST",
      );
      setSuggestions(result.rooms.map((room, i) => ({ ...room, key: `${i}-${room.label}` })));
      if (!result.rooms.length) setDetectError("The AI found no rooms on this plan. Draw them yourself.");
    } catch (error) {
      setSuggestions(null);
      setDetectError(errorMessage(error, "The AI did not answer. Try again, or draw the rooms yourself."));
    } finally {
      setDetecting(false);
    }
  }

  function discard(key: string) {
    setSuggestions((list) => (list ?? []).filter((s) => s.key !== key));
    setSelectedSuggestion(null);
  }

  async function outlineFromSuggestion(suggestion: Suggestion, room: Room) {
    try {
      await tenantRequest<Room>(tenantId, `/v1/offices/rooms/${room.id}`, "PATCH", {
        outline: suggestion.outline,
        outline_source: "ai",
      });
      message.success(`Outline of ${room.name} saved from the AI suggestion.`);
      discard(suggestion.key);
      void load();
    } catch (error) {
      message.error(errorMessage(error, "Could not save the outline. Please try again."));
    }
  }

  function deleteRoom(target: Room) {
    modal.confirm({
      title: `Delete room “${target.name}”?`,
      content: "Use this for a room added by mistake. To stop leasing a room, make it inactive instead.",
      okText: "Delete room",
      okButtonProps: { danger: true },
      cancelText: "Cancel",
      onOk: async () => {
        try {
          await tenantRequest(tenantId, `/v1/offices/rooms/${target.id}`, "DELETE");
          message.success(`Room ${target.name} deleted.`);
          void load();
        } catch (error) {
          message.error(errorMessage(error, "Could not delete the room. Please try again."));
        }
      },
    });
  }

  if (failed) {
    return (
      <Alert
        type="error"
        role="alert"
        showIcon
        title="Could not load this floor."
        description={<Link href="/admin/offices">Back to all floors</Link>}
      />
    );
  }
  if (!floor) return <p className="ops-note">Loading the floor…</p>;

  const uploadButton = (label: string, primary = false) => (
    <Upload
      accept={PLAN_ACCEPT}
      showUploadList={false}
      beforeUpload={(file) => {
        void upload(file);
        return false;
      }}
    >
      <Button type={primary ? "primary" : "default"} loading={uploading}>
        {label}
      </Button>
    </Upload>
  );

  const startDrawing = (mode: Drawing["mode"], room: Room | null = null) => {
    setSelectedId(room?.id ?? null);
    setDrawing({ mode, room });
  };

  const columns: TableColumnsType<Room> = [
    {
      title: "Room",
      dataIndex: "name",
      render: (name: string, r) => (
        <Button type="link" className="link-button" onClick={() => setRoomForm({ room: r, outline: null })}>
          <strong>{name}</strong>
        </Button>
      ),
    },
    { title: "Type", dataIndex: "kind", width: 130, render: (k: Room["kind"]) => ROOM_KIND_NAMES[k].en },
    { title: "Seats", dataIndex: "max_seats", width: 80, align: "right" },
    {
      title: "Parking",
      key: "parking",
      width: 170,
      render: (_, r) => (
        <span
          className="nowrap"
          title={`${plural(r.car_parking, "car space")} and ${plural(r.scooter_parking, "scooter space")}`}
        >
          {r.car_parking} car · {r.scooter_parking} scooter
        </span>
      ),
    },
    { title: "Area", dataIndex: "area_m2", width: 100, align: "right", render: (a: string) => `${Number(a)} m²` },
    {
      title: "Monthly fee",
      key: "fee",
      width: 170,
      align: "right",
      render: (_, r) => (
        <>
          {formatVnd(r.monthly_fee)}
          {r.kind === "cowork" && <span className="ops-note"> / seat</span>}
          {r.monthly_service_fee != null && (
            <div className="ops-note">+ {formatVnd(r.monthly_service_fee)} service</div>
          )}
        </>
      ),
    },
    {
      title: "Leased today",
      key: "occupancy",
      width: 190,
      render: (_, r) =>
        r.occupancy ? (
          <Button type="link" className="link-button" onClick={() => setLeasesOf(r)}>
            {occupancyText(r)}
          </Button>
        ) : (
          <span className="ops-note">Free</span>
        ),
    },
    {
      title: "Outline",
      key: "outline",
      width: 130,
      render: (_, r) =>
        !r.outline ? (
          <Chip tone="warn">Not drawn</Chip>
        ) : r.outline_to_check ? (
          <Chip tone="warn" title="The plan was replaced; draw the outline again if it moved">
            To check
          </Chip>
        ) : (
          <Chip tone="info">{r.outline_source === "ai" ? "From AI" : "Drawn"}</Chip>
        ),
    },
    {
      title: "Status",
      dataIndex: "status",
      width: 100,
      render: (status: Room["status"]) =>
        status === "active" ? <Chip tone="active">Active</Chip> : <Chip tone="inactive">Inactive</Chip>,
    },
    {
      title: "",
      key: "actions",
      width: 110,
      render: (_, r) => (
        <Dropdown
          trigger={["click"]}
          menu={{
            items: [
              { key: "edit", label: "Edit room" },
              { key: "leases", label: "Leases" },
              {
                key: "rect",
                label: r.outline ? "Draw outline again (rectangle)" : "Draw outline (rectangle)",
                disabled: !floor.plan,
              },
              {
                key: "polygon",
                label: r.outline ? "Draw outline again (polygon)" : "Draw outline (polygon)",
                disabled: !floor.plan,
              },
              { key: "delete", label: "Delete room", danger: true },
            ],
            onClick: ({ key }) => {
              if (key === "edit") setRoomForm({ room: r, outline: null });
              else if (key === "leases") setLeasesOf(r);
              else if (key === "delete") deleteRoom(r);
              else startDrawing(key as Drawing["mode"], r);
            },
          }}
        >
          <Button size="small">Actions ▾</Button>
        </Dropdown>
      ),
    },
  ];

  const drawHint =
    drawing?.mode === "rect"
      ? "Drag across the room on the plan."
      : "Click each corner of the room. Click the first corner again, or press Enter, to finish. Backspace removes the last corner.";

  return (
    <>
      <p className="ops-note breadcrumb">
        <Link href="/admin/offices">Office spaces</Link> › {floor.name}
      </p>
      <SectionHeader
        title={floor.name}
        lead={`${plural(rooms.length, "room")}. Draw a room on the plan, then fill in its seats, parking, area and fees.`}
      />

      {floor.rooms_to_check > 0 && (
        <Alert
          type="warning"
          role="alert"
          showIcon
          className="plan-alert"
          title={`A new plan was uploaded. Check the outlines of ${plural(floor.rooms_to_check, "room")} marked “To check”, and draw them again where they moved.`}
        />
      )}

      <div className="list-card plan-card">
        <div className="list-card-head">
          <span>Floor plan</span>
          <div className="plan-toolbar">
            {floor.plan && !drawing && (
              <>
                <Button type="primary" onClick={() => startDrawing("rect")}>
                  Draw a room (rectangle)
                </Button>
                <Button onClick={() => startDrawing("polygon")}>Draw a room (polygon)</Button>
                <Button loading={detecting} onClick={() => void detect()}>
                  {detecting ? "Reading the plan…" : "Detect rooms (AI)"}
                </Button>
                {uploadButton("Replace plan")}
              </>
            )}
            {drawing && (
              <Button onClick={() => setDrawing(null)}>Cancel drawing</Button>
            )}
            {!floor.plan && uploadButton("Upload plan", true)}
          </div>
        </div>
        {drawing && (
          <p className="plan-hint" role="status">
            {drawing.room ? `New outline for ${drawing.room.name}: ` : "New room: "}
            {drawHint} Press Escape to cancel.
          </p>
        )}
        {floor.plan ? (
          <FloorPlanEditor
            imageUrl={imageUrl}
            plan={floor.plan}
            rooms={rooms}
            selectedId={selectedId}
            mode={drawing?.mode ?? "view"}
            suggestions={suggestions ?? []}
            selectedSuggestion={selectedSuggestion}
            onSelectSuggestion={setSelectedSuggestion}
            onSelect={(room) => {
              setSelectedId(room.id);
              setRoomForm({ room, outline: null });
            }}
            onShape={onShape}
            onCancel={() => setDrawing(null)}
          />
        ) : (
          <Empty
            className="plan-empty"
            description="No plan yet. Upload the floor plan as a PNG, JPEG or WebP image (up to 10 MB), then draw the rooms on it."
          />
        )}
      </div>

      {detectError && <Alert type="warning" role="alert" showIcon className="plan-alert" title={detectError} />}

      {suggestions && suggestions.length > 0 && (
        <SuggestionsCard
          suggestions={suggestions}
          rooms={rooms}
          selected={selectedSuggestion}
          onSelect={setSelectedSuggestion}
          onAdd={(s) => setRoomForm({ room: null, outline: null, suggestion: s })}
          onUseOutline={(s, room) => void outlineFromSuggestion(s, room)}
          onDiscard={discard}
          onDiscardAll={() => {
            setSuggestions(null);
            setSelectedSuggestion(null);
          }}
        />
      )}

      <div className="list-card">
        <div className="list-card-head">
          <span>Rooms</span>
          <Button onClick={() => setRoomForm({ room: null, outline: null })}>Add a room without drawing</Button>
        </div>
        <Table<Room>
          rowKey="id"
          columns={columns}
          dataSource={rooms}
          pagination={false}
          rowClassName={(r) => (r.id === selectedId ? "room-row-selected" : "")}
          locale={{ emptyText: <Empty description="No rooms yet. Draw the first one on the plan." /> }}
        />
      </div>

      {leasesOf && (
        <LeasesDrawer
          key={leasesOf.id}
          tenantId={tenantId}
          room={rooms.find((r) => r.id === leasesOf.id) ?? leasesOf}
          open
          onClose={() => setLeasesOf(null)}
          onChanged={() => void load()}
        />
      )}

      <RoomDrawer
        key={roomForm?.room?.id ?? roomForm?.suggestion?.key ?? "new"}
        tenantId={tenantId}
        floorId={floorId}
        open={roomForm !== null}
        room={roomForm?.room ?? null}
        outline={roomForm?.outline ?? null}
        suggestion={roomForm?.suggestion ?? null}
        m2PerSeat={m2PerSeat}
        onClose={() => setRoomForm(null)}
        onSaved={(saved) => {
          if (roomForm?.suggestion) discard(roomForm.suggestion.key);
          setRoomForm(null);
          setSelectedId(saved.id);
          void load();
        }}
      />
    </>
  );
}

/**
 * DC-76: the rooms the AI found on the plan, shown dashed on it. Each is a suggestion: staff
 * add it as a room (filling in seats and fees), use it as the outline of a room with the same
 * name, or discard it. The AI never saves a room.
 */
function SuggestionsCard({
  suggestions,
  rooms,
  selected,
  onSelect,
  onAdd,
  onUseOutline,
  onDiscard,
  onDiscardAll,
}: {
  suggestions: Suggestion[];
  rooms: Room[];
  selected: string | null;
  onSelect: (key: string) => void;
  onAdd: (s: Suggestion) => void;
  onUseOutline: (s: Suggestion, room: Room) => void;
  onDiscard: (key: string) => void;
  onDiscardAll: () => void;
}) {
  const byId = new Map(rooms.map((r) => [r.id, r]));
  const columns: TableColumnsType<Suggestion> = [
    {
      title: "Suggested room",
      dataIndex: "label",
      render: (label: string, s) => (
        <Button type="link" className="link-button" onClick={() => onSelect(s.key)}>
          <strong>{label}</strong>
        </Button>
      ),
    },
    {
      title: "Type (AI)",
      dataIndex: "kind_hint",
      width: 150,
      render: (hint: Suggestion["kind_hint"]) => KIND_HINT_NAMES[hint],
    },
    {
      title: "Seats",
      key: "seats",
      width: 150,
      render: (_, s) =>
        s.seats == null ? (
          <span className="ops-note">Enter them</span>
        ) : (
          <span title={s.seats_source === "desks" ? "Desks the AI counted on the plan" : "Worked out from the area"}>
            {s.seats} <span className="ops-note">{s.seats_source === "desks" ? "desks counted" : "from area"}</span>
          </span>
        ),
    },
    {
      title: "Area on plan",
      dataIndex: "area_m2",
      width: 120,
      align: "right",
      render: (a: string | null) => (a ? `${Number(a)} m²` : <span className="ops-note">Not printed</span>),
    },
    {
      title: "",
      key: "actions",
      width: 320,
      align: "right",
      render: (_, s) => {
        const existing = s.existing_room_id ? byId.get(s.existing_room_id) : undefined;
        return (
          <div className="plan-toolbar suggestion-actions">
            {existing ? (
              <Button size="small" type="primary" onClick={() => onUseOutline(s, existing)}>
                Use as outline of {existing.name}
              </Button>
            ) : (
              <Button size="small" type="primary" onClick={() => onAdd(s)}>
                Add as room
              </Button>
            )}
            <Button size="small" onClick={() => onDiscard(s.key)}>
              Discard
            </Button>
          </div>
        );
      },
    },
  ];
  return (
    <div className="list-card plan-card">
      <div className="list-card-head">
        <span>
          AI suggestions <Chip tone="warn">{plural(suggestions.length, "room")} to check</Chip>
        </span>
        <Button onClick={onDiscardAll}>Discard all</Button>
      </div>
      <p className="ops-note ai-note">
        Found by the AI from the plan and shown dashed on it. Nothing is saved until you add a room. Check each outline
        and name; the AI does not set seats, parking or fees.
      </p>
      <Table<Suggestion>
        rowKey="key"
        columns={columns}
        dataSource={suggestions}
        pagination={false}
        rowClassName={(s) => (s.key === selected ? "room-row-selected" : "")}
      />
    </div>
  );
}
