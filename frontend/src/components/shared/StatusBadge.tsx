import type { CallStatus } from "../../types";
import { STATUS_COLORS, STATUS_BG } from "../../utils/format";

interface Props {
  status: CallStatus;
  size?: "sm" | "md";
}

export default function StatusBadge({ status, size = "md" }: Props) {
  const style: React.CSSProperties = {
    display: "inline-block",
    padding: size === "sm" ? "2px 8px" : "4px 12px",
    borderRadius: "999px",
    fontSize: size === "sm" ? "11px" : "12px",
    fontWeight: 600,
    letterSpacing: "0.04em",
    color: STATUS_COLORS[status] || "var(--gray)",
    background: STATUS_BG[status] || "var(--gray-bg)",
    border: "1px solid var(--border)",
    whiteSpace: "nowrap",
  };
  return <span style={style}>{status}</span>;
}
