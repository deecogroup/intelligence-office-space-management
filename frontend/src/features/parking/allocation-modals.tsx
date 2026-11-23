"use client";

import { Alert, App, Checkbox, Form, Input, Modal, Select, Typography } from "antd";
import { useEffect, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import type { VehicleListItem } from "@/features/directory/types";
import { errorMessage } from "@/lib/api";
import {
  type Availability,
  END_REASONS,
  type ParkedVehicle,
  VEHICLE_TYPE_NAMES,
  formatDate,
  localToday,
} from "./types";

type Done = () => void;

function useSubmit(onDone: Done, success: string) {
  const { message } = App.useApp();
  const [saving, setSaving] = useState(false);
  async function run(action: () => Promise<unknown>) {
    setSaving(true);
    try {
      await action();
      message.success(success);
      onDone();
    } catch (error) {
      message.error(errorMessage(error, "Không lưu được. Vui lòng thử lại."));
    } finally {
      setSaving(false);
    }
  }
  return { saving, run };
}

type CreateValues = {
  vehicle_id: string;
  start_date: string;
  end_date?: string;
  space_id: string;
  issue_card: boolean;
};

export function CreateAllocationModal({
  tenantId,
  open,
  onClose,
  onSaved,
}: {
  tenantId: string;
  open: boolean;
  onClose: Done;
  onSaved: Done;
}) {
  const [form] = Form.useForm<CreateValues>();
  const [vehicles, setVehicles] = useState<VehicleListItem[]>([]);
  const [spaces, setSpaces] = useState<Availability | null>(null);
  const [stock, setStock] = useState<number | null>(null);
  const vehicleId = Form.useWatch("vehicle_id", form);
  const startDate = Form.useWatch("start_date", form);
  const vehicle = vehicles.find((v) => v.id === vehicleId);
  const { saving, run } = useSubmit(() => {
    form.resetFields();
    onSaved();
  }, "Đã thêm đăng ký đậu xe.");

  useEffect(() => {
    if (!open) return;
    void tenantRequest<VehicleListItem[]>(tenantId, "/v1/directory/vehicles").then(setVehicles);
    void tenantRequest<{ in_stock: number }>(tenantId, "/v1/parking/cards/stock").then((r) =>
      setStock(r.in_stock),
    );
  }, [open, tenantId]);

  useEffect(() => {
    if (!open || !vehicle || !startDate) return;
    const query = new URLSearchParams({
      vehicle_type: vehicle.vehicle_type,
      start_date: startDate,
      limit: "500",
    });
    void tenantRequest<Availability>(tenantId, `/v1/parking/availability?${query}`).then(
      setSpaces,
    );
  }, [open, tenantId, vehicle, startDate]);

  const spaceOptions =
    vehicle && startDate && spaces
      ? spaces.candidates.map((s) => ({ value: s.space_id, label: `${s.number} (${s.zone_name})` }))
      : [];

  return (
    <Modal
      title="Thêm đăng ký đậu xe"
      open={open}
      okText="Thêm"
      cancelText="Hủy"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      <Form
        form={form}
        layout="vertical"
        initialValues={{ start_date: localToday(), issue_card: true }}
        onValuesChange={(changed) => {
          if ("vehicle_id" in changed || "start_date" in changed) {
            form.setFieldValue("space_id", undefined);
          }
        }}
        onFinish={(values) =>
          run(() =>
            tenantRequest<ParkedVehicle>(tenantId, "/v1/parking/allocations", "POST", {
              ...values,
              end_date: values.end_date || null,
            }),
          )
        }
      >
        <Form.Item name="vehicle_id" label="Xe" rules={[{ required: true, message: "Chọn xe" }]}>
          <Select
            showSearch={{ optionFilterProp: "label" }}
            placeholder="Tìm theo biển số, chủ xe hoặc công ty"
            options={vehicles.map((v) => ({
              value: v.id,
              label: `${v.plate_raw} · ${v.member_name} · ${v.company_name}`,
            }))}
          />
        </Form.Item>
        {vehicle && (
          <Typography.Paragraph type="secondary" style={{ marginTop: -12 }}>
            {VEHICLE_TYPE_NAMES[vehicle.vehicle_type]}
            {vehicle.brand_model ? ` · ${vehicle.brand_model}` : ""}
          </Typography.Paragraph>
        )}
        <div style={{ display: "flex", gap: 12 }}>
          <Form.Item
            name="start_date"
            label="Ngày bắt đầu"
            rules={[{ required: true, message: "Chọn ngày" }]}
            style={{ flex: 1 }}
          >
            <Input type="date" />
          </Form.Item>
          <Form.Item name="end_date" label="Ngày kết thúc (nếu có)" style={{ flex: 1 }}>
            <Input type="date" min={startDate} />
          </Form.Item>
        </div>
        <Form.Item
          name="space_id"
          label="Chỗ đậu còn trống"
          rules={[{ required: true, message: "Chọn chỗ đậu" }]}
          extra={
            vehicle && spaces && spaces.free_count === 0
              ? "Không còn chỗ trống cho loại xe này từ ngày đã chọn."
              : undefined
          }
        >
          <Select
            placeholder={vehicle ? "Chọn chỗ" : "Chọn xe trước"}
            disabled={!vehicle}
            options={spaceOptions}
          />
        </Form.Item>
        <Form.Item name="issue_card" valuePropName="checked">
          <Checkbox>
            Cấp thẻ từ kho {stock !== null && <Typography.Text type="secondary">(còn {stock} thẻ)</Typography.Text>}
          </Checkbox>
        </Form.Item>
      </Form>
    </Modal>
  );
}

export function EditAllocationModal({
  tenantId,
  row,
  onClose,
  onSaved,
}: {
  tenantId: string;
  row: ParkedVehicle | null;
  onClose: Done;
  onSaved: Done;
}) {
  const [form] = Form.useForm<{ start_date: string; end_date?: string }>();
  const { saving, run } = useSubmit(onSaved, "Đã sửa ngày.");
  const start = Form.useWatch("start_date", form);
  return (
    <Modal
      title={row ? `Sửa ngày · ${row.plate} · chỗ ${row.space_number}` : ""}
      open={row !== null}
      okText="Lưu"
      cancelText="Hủy"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      {row && (
        <Form
          form={form}
          layout="vertical"
          initialValues={{ start_date: row.start_date, end_date: row.end_date ?? "" }}
          onFinish={(values) =>
            run(() =>
              tenantRequest(tenantId, `/v1/parking/allocations/${row.allocation_id}`, "PATCH", {
                start_date: values.start_date,
                end_date: values.end_date || null,
              }),
            )
          }
        >
          <Typography.Paragraph type="secondary">
            Dùng để sửa ngày nhập sai. Khi khách ngừng thuê, dùng &quot;Kết thúc&quot; để khóa thẻ.
          </Typography.Paragraph>
          <Form.Item
            name="start_date"
            label="Ngày bắt đầu"
            rules={[{ required: true, message: "Chọn ngày" }]}
          >
            <Input type="date" />
          </Form.Item>
          <Form.Item name="end_date" label="Ngày kết thúc (để trống nếu không thời hạn)">
            <Input type="date" min={start} />
          </Form.Item>
        </Form>
      )}
    </Modal>
  );
}

export function EndAllocationModal({
  tenantId,
  row,
  onClose,
  onSaved,
}: {
  tenantId: string;
  row: ParkedVehicle | null;
  onClose: Done;
  onSaved: Done;
}) {
  const [form] = Form.useForm<{ end_date: string; end_reason: keyof typeof END_REASONS }>();
  const { saving, run } = useSubmit(onSaved, "Đã kết thúc đăng ký.");
  return (
    <Modal
      title={row ? `Kết thúc · ${row.plate} · chỗ ${row.space_number}` : ""}
      open={row !== null}
      okText="Kết thúc"
      okButtonProps={{ danger: true }}
      cancelText="Hủy"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      {row && (
        <Form
          form={form}
          layout="vertical"
          initialValues={{ end_date: localToday(), end_reason: "ended_by_staff" }}
          onFinish={(values) =>
            run(() =>
              tenantRequest(tenantId, `/v1/parking/allocations/${row.allocation_id}/end`, "POST", values),
            )
          }
        >
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 16 }}
            title={
              row.card_code
                ? `Thẻ ${row.card_code} sẽ bị khóa sau ngày kết thúc.`
                : "Đăng ký này chưa có thẻ."
            }
          />
          <Form.Item
            name="end_date"
            label="Ngày cuối sử dụng"
            rules={[{ required: true, message: "Chọn ngày" }]}
            extra={`Bắt đầu từ ${formatDate(row.start_date)}.`}
          >
            <Input type="date" min={row.start_date} />
          </Form.Item>
          <Form.Item name="end_reason" label="Lý do">
            <Select
              options={Object.entries(END_REASONS).map(([value, label]) => ({ value, label }))}
            />
          </Form.Item>
        </Form>
      )}
    </Modal>
  );
}

export function VoidAllocationModal({
  tenantId,
  row,
  onClose,
  onSaved,
}: {
  tenantId: string;
  row: ParkedVehicle | null;
  onClose: Done;
  onSaved: Done;
}) {
  const [form] = Form.useForm<{ reason: string }>();
  const { saving, run } = useSubmit(onSaved, "Đã hủy đăng ký.");
  return (
    <Modal
      title={row ? `Hủy đăng ký · ${row.plate} · chỗ ${row.space_number}` : ""}
      open={row !== null}
      okText="Hủy đăng ký"
      okButtonProps={{ danger: true }}
      cancelText="Đóng"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      {row && (
        <Form
          form={form}
          layout="vertical"
          onFinish={(values) =>
            run(() =>
              tenantRequest(tenantId, `/v1/parking/allocations/${row.allocation_id}/void`, "POST", values),
            )
          }
        >
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            title="Chỉ dùng khi duyệt nhầm. Đăng ký sẽ không còn được tính ở đâu, thẻ (nếu có) trả về kho. Không thể hoàn tác."
          />
          <Form.Item
            name="reason"
            label="Lý do hủy"
            rules={[{ required: true, whitespace: true, message: "Nhập lý do" }]}
          >
            <Input.TextArea rows={2} maxLength={300} />
          </Form.Item>
        </Form>
      )}
    </Modal>
  );
}
