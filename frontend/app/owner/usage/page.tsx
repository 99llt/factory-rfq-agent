import { OwnerApp } from "../trial-app";
import { ownerApiBaseUrl } from "../owner-api-base";

export default function OwnerUsagePage() {
  return <OwnerApp apiBaseUrl={ownerApiBaseUrl()} initialView="usage" />;
}
