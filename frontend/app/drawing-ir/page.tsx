import type { Metadata } from "next";
import { ownerApiBaseUrl } from "../owner/owner-api-base";
import { DrawingIrValidation } from "./drawing-ir-validation";

export const metadata: Metadata = {
  title: "Drawing IR 人工验收 | 工厂询单 Agent",
  description: "检查图纸观察、特征绑定、双置信度和原图证据。",
};

export default function DrawingIrPage() {
  return <DrawingIrValidation apiBaseUrl={ownerApiBaseUrl()} />;
}
