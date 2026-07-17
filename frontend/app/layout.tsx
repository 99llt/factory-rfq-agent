import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "工厂询单助手 · 客户演示",
  description: "模拟客户发送机加工询盘，体验需求提取、图纸理解、澄清追问与安全转人工。",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
