"use client";

import { App, ConfigProvider } from "antd";
import enUS from "antd/locale/en_US";
import type { ReactNode } from "react";

// Tokens follow the staff app UI/UX mock (DC-30): navy ink, teal accent, square corners.
const THEME = {
  token: {
    colorPrimary: "#3c849b",
    colorText: "#1a2b3c",
    colorTextSecondary: "#5a6b7a",
    colorBorder: "#c9d3db",
    colorBorderSecondary: "#e1e5e9",
    colorBgLayout: "#f5f8fa",
    borderRadius: 0,
    fontSize: 14,
    controlHeight: 38,
    boxShadow: "none",
    fontFamily: '"Outfit", system-ui, -apple-system, "Segoe UI", sans-serif',
  },
  components: {
    Table: { headerBg: "#f5f8fa", headerColor: "#5a6b7a", headerSplitColor: "transparent", borderColor: "#e1e5e9" },
    Button: { primaryShadow: "none", defaultShadow: "none", fontWeight: 600 },
    Card: { borderRadiusLG: 0 },
  },
};

export function AntdProvider({ children }: { children: ReactNode }) {
  return (
    <ConfigProvider locale={enUS} theme={THEME}>
      <App>{children}</App>
    </ConfigProvider>
  );
}
