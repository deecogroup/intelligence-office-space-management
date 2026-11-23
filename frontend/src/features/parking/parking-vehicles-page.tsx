"use client";

import {
  App,
  Button,
  Card,
  ConfigProvider,
  Dropdown,
  Input,
  Select,
  Space,
  Statistic,
  Table,
  Typography,
} from "antd";
import type { TableColumnsType } from "antd";
import { useCallback, useEffect, useState } from "react";
import { TenantSelect, tenantRequest, useDevTenant } from "@/features/dev-tenant";
import {
  CreateAllocationModal,
  EditAllocationModal,
  EndAllocationModal,
  VoidAllocationModal,
} from "./allocation-modals";
import { type CompanyVehicles, type ParkedVehicle, formatDate, localToday } from "./types";

/** Fee columns stay empty until Billing (#33) provides `calculate_line`. */
const NOT_YET = "";

type Action = "edit" | "end" | "void";

function note(row: ParkedVehicle) {
  const parts = [`Chỗ ${row.space_number}`];
  if (!row.card_code) parts.push("chưa cấp thẻ");
  else if (row.card_status === "locked") parts.push("thẻ đã khóa");
  return parts.join(", ");
}

function buildColumns(onAction: (action: Action, row: ParkedVehicle) => void) {
  const columns: TableColumnsType<ParkedVehicle> = [
    { title: "STT", key: "index", width: 56, align: "center", render: (_, __, i) => i + 1 },
    { title: "Tên CTY", dataIndex: "company_name", width: 170 },
    {
      title: (
        <>
          Mã Thẻ
          <br />
          (Tòa nhà cấp)
        </>
      ),
      dataIndex: "card_code",
      width: 110,
      align: "center",
      render: (code: string | null) => code ?? "",
    },
    { title: "Chủ xe", dataIndex: "member_name", width: 170 },
    { title: "Số xe", dataIndex: "plate", width: 130 },
    {
      title: "Loại nhãn hiệu xe",
      dataIndex: "brand_model",
      width: 150,
      render: (value: string | null) => value ?? "",
    },
    {
      title: "Xe 04 bánh",
      key: "car",
      width: 90,
      align: "center",
      render: (_, row) => (row.vehicle_type === "car" ? 1 : ""),
    },
    {
      title: "Xe 02 bánh",
      key: "scooter",
      width: 90,
      align: "center",
      render: (_, row) => (row.vehicle_type === "scooter" ? 1 : ""),
    },
    {
      title: "Ngày bắt đầu",
      dataIndex: "start_date",
      width: 115,
      align: "center",
      render: formatDate,
    },
    {
      title: "Ngày kết thúc",
      dataIndex: "end_date",
      width: 115,
      align: "center",
      render: (value: string | null) => (value ? formatDate(value) : ""),
    },
    {
      title: "Tính Phí",
      children: [
        { title: "1 Tháng", key: "fee_month", width: 85, align: "center", render: () => NOT_YET },
        { title: "1/2 Tháng", key: "fee_half", width: 85, align: "center", render: () => NOT_YET },
      ],
    },
    { title: "Thành tiền", key: "amount", width: 100, align: "right", render: () => NOT_YET },
    { title: "Thuế (10%)", key: "tax", width: 95, align: "right", render: () => NOT_YET },
    { title: "Tổng cộng", key: "total", width: 100, align: "right", render: () => NOT_YET },
    { title: "Ghi chú", key: "note", width: 190, render: (_, row) => note(row) },
    {
      title: "Thao tác",
      key: "actions",
      width: 110,
      fixed: "right",
      align: "center",
      render: (_, row) => (
        <Dropdown
          trigger={["click"]}
          menu={{
            items: [
              { key: "edit", label: "Sửa ngày" },
              { key: "end", label: "Kết thúc", disabled: row.card_status === "locked" },
              { type: "divider" },
              { key: "void", label: "Hủy (duyệt nhầm)", danger: true },
            ],
            onClick: ({ key }) => onAction(key as Action, row),
          }}
        >
          <Button size="small" aria-label={`Thao tác ${row.plate}`}>
            Thao tác ▾
          </Button>
        </Dropdown>
      ),
    },
  ];
  return columns;
}

export function ParkingVehiclesPage() {
  const { message } = App.useApp();
  const [tenantId, setTenantId] = useDevTenant();
  const [companyId, setCompanyId] = useState<string | undefined>();
  const [onDate, setOnDate] = useState(localToday);
  const [toDate, setToDate] = useState("");
  const [vehicles, setVehicles] = useState<ParkedVehicle[]>([]);
  const [companies, setCompanies] = useState<CompanyVehicles[]>([]);
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [action, setAction] = useState<{ kind: Action; row: ParkedVehicle } | null>(null);

  const fetchData = useCallback(() => {
    const period = new URLSearchParams({ on_date: onDate });
    if (toDate) period.set("to_date", toDate);
    const query = new URLSearchParams(period);
    query.set("limit", "500");
    if (companyId) query.set("company_id", companyId);
    return Promise.all([
      tenantRequest<ParkedVehicle[]>(tenantId, `/v1/parking/vehicles?${query}`),
      tenantRequest<CompanyVehicles[]>(tenantId, `/v1/parking/companies?${period}`),
    ])
      .then(([vehicleRows, companyRows]) => {
        setVehicles(vehicleRows);
        setCompanies(companyRows);
      })
      .catch(() => message.error("Không tải được danh sách xe."))
      .finally(() => setLoading(false));
  }, [tenantId, companyId, onDate, toDate, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  // Filter changes re-run the effect above; show the spinner until it finishes.
  function startLoading() {
    setLoading(true);
  }

  function reload() {
    startLoading();
    void fetchData();
  }

  function afterSave() {
    setCreating(false);
    setAction(null);
    reload();
  }

  const cars = vehicles.filter((v) => v.vehicle_type === "car").length;
  const scooters = vehicles.length - cars;
  const close = () => setAction(null);
  const rowFor = (kind: Action) => (action?.kind === kind ? action.row : null);

  return (
    <Space orientation="vertical" size="large" style={{ width: "100%" }}>
      <div>
        <Typography.Title level={2}>Danh sách đăng ký đậu xe</Typography.Title>
        <Typography.Text type="secondary">
          Xe có chỗ đậu trong khoảng ngày đã chọn. Để trống &quot;Đến ngày&quot; để xem cả các
          chỗ bắt đầu sau này.
        </Typography.Text>
      </div>

      <Card>
        <Space wrap size="middle">
          <TenantSelect
            value={tenantId}
            onChange={(value) => {
              startLoading();
              setTenantId(value);
              setCompanyId(undefined);
            }}
          />
          <label className="filter-field">
            <Typography.Text type="secondary">Công ty</Typography.Text>
            <Select
              aria-label="Công ty"
              style={{ width: 220 }}
              allowClear
              placeholder="Tất cả công ty"
              value={companyId}
              onChange={(value) => {
                startLoading();
                setCompanyId(value);
              }}
              options={companies.map((c) => ({
                value: c.company_id,
                label: `${c.company_name} (${c.vehicle_count} xe)`,
              }))}
            />
          </label>
          <label className="filter-field">
            <Typography.Text type="secondary">Từ ngày</Typography.Text>
            <Input
              aria-label="Từ ngày"
              type="date"
              style={{ width: 170 }}
              value={onDate}
              max={toDate || undefined}
              onChange={(e) => {
                if (!e.target.value) return;
                startLoading();
                setOnDate(e.target.value);
              }}
            />
          </label>
          <label className="filter-field">
            <Typography.Text type="secondary">Đến ngày</Typography.Text>
            <Input
              aria-label="Đến ngày"
              type="date"
              style={{ width: 170 }}
              value={toDate}
              min={onDate}
              onChange={(e) => {
                startLoading();
                setToDate(e.target.value);
              }}
            />
          </label>
          <Button onClick={reload} style={{ marginTop: 22 }}>
            Tải lại
          </Button>
        </Space>
      </Card>

      <Space size="large" wrap>
        <Card size="small">
          <Statistic title="Tổng số xe" value={vehicles.length} loading={loading} />
        </Card>
        <Card size="small">
          <Statistic title="Xe 04 bánh" value={cars} loading={loading} />
        </Card>
        <Card size="small">
          <Statistic title="Xe 02 bánh" value={scooters} loading={loading} />
        </Card>
      </Space>

      <Card
        title="Danh sách xe"
        extra={
          <Space>
            <Typography.Text type="secondary">
              Tính phí, thành tiền và thuế sẽ có khi module Billing (#33) xong.
            </Typography.Text>
            <Button type="primary" onClick={() => setCreating(true)}>
              Thêm đăng ký
            </Button>
          </Space>
        }
      >
        <ConfigProvider theme={{ components: { Table: { headerBg: "#e2efda" } } }}>
          <Table<ParkedVehicle>
            className="parking-sheet"
            rowKey="allocation_id"
            bordered
            size="small"
            loading={loading}
            dataSource={vehicles}
            columns={buildColumns((kind, row) => setAction({ kind, row }))}
            pagination={{ pageSize: 50, hideOnSinglePage: true }}
            scroll={{ x: 1900 }}
            locale={{ emptyText: "Không có xe nào." }}
            summary={() =>
              vehicles.length > 0 && (
                <Table.Summary.Row className="parking-sheet-total">
                  <Table.Summary.Cell index={0} colSpan={6}>
                    Tổng cộng
                  </Table.Summary.Cell>
                  <Table.Summary.Cell index={6} align="center">
                    {cars}
                  </Table.Summary.Cell>
                  <Table.Summary.Cell index={7} align="center">
                    {scooters}
                  </Table.Summary.Cell>
                  <Table.Summary.Cell index={8} colSpan={10} />
                </Table.Summary.Row>
              )
            }
          />
        </ConfigProvider>
      </Card>

      <CreateAllocationModal
        tenantId={tenantId}
        open={creating}
        onClose={() => setCreating(false)}
        onSaved={afterSave}
      />
      <EditAllocationModal
        tenantId={tenantId}
        row={rowFor("edit")}
        onClose={close}
        onSaved={afterSave}
      />
      <EndAllocationModal
        tenantId={tenantId}
        row={rowFor("end")}
        onClose={close}
        onSaved={afterSave}
      />
      <VoidAllocationModal
        tenantId={tenantId}
        row={rowFor("void")}
        onClose={close}
        onSaved={afterSave}
      />
    </Space>
  );
}
