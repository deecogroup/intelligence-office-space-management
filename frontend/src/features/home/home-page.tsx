"use client";

import { Alert, Button, Card, Space, Typography } from "antd";
import { useState } from "react";
import { apiRequest } from "@/lib/api";

export function HomePage() {
  const [status, setStatus] = useState<"idle" | "loading" | "success" | "error">("idle");

  async function checkConnection() {
    setStatus("loading");
    try {
      const health = await apiRequest<{ status: string }>("/health");
      setStatus(health.status === "ok" ? "success" : "error");
    } catch {
      setStatus("error");
    }
  }

  return (
    <Card>
      <Space orientation="vertical" size="large" style={{ width: "100%" }}>
        <div>
          <Typography.Title level={1}>Chào mừng đến với DeeCo</Typography.Title>
          <Typography.Paragraph>
            Không gian làm việc chung của đội ngũ.
          </Typography.Paragraph>
        </div>
        <Button type="primary" loading={status === "loading"} onClick={checkConnection}>
          Kiểm tra kết nối
        </Button>
        {status === "success" && (
          <Alert type="success" showIcon title="Đã kết nối tới máy chủ ứng dụng." />
        )}
        {status === "error" && (
          <Alert type="error" showIcon title="Chưa kết nối được. Vui lòng thử lại sau." />
        )}
      </Space>
    </Card>
  );
}
