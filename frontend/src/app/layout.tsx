import type { Metadata } from "next";
import type { ReactNode } from "react";
import { AntdRegistry } from "@ant-design/nextjs-registry";
import { AntdProvider } from "@/providers/antd-provider";
import "antd/dist/reset.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "DeeCo Initiatives",
  description: "Workspace for the DeeCo team",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <AntdRegistry>
          <AntdProvider>{children}</AntdProvider>
        </AntdRegistry>
      </body>
    </html>
  );
}
