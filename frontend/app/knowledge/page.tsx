import type { Metadata } from "next";
import { KnowledgeApp } from "./knowledge-app";

export const metadata: Metadata = {
  title: "知识资料 · 智询台",
  description: "工厂知识资料上传、处理、审核、发布与问答验证。",
};

export default function KnowledgePage() {
  return <KnowledgeApp />;
}
