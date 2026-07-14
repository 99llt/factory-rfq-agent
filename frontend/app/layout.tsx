import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "智询台 · 工厂询单客服后台",
  description: "机加工工厂内部询单、报价、双审核与知识治理工作台。",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
