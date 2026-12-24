import { useEffect, useId, useRef, useState } from "react";
import { useDialogFocus } from "../../utils/useDialogFocus";

interface Props {
  title: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  onConfirm: () => Promise<void> | void;
  onClose: () => void;
}

export default function ConfirmDialog({
  title,
  message,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  danger = true,
  onConfirm,
  onClose,
}: Props) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const cancelBtn = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const messageId = useId();
  const busy = useRef(false);
  busy.current = loading;
  useDialogFocus(box, () => { if (!busy.current) onClose(); });
  useEffect(() => { cancelBtn.current?.focus(); }, []);      // Cancel is the safe default for a destructive action

  const handleConfirm = async () => {
    setLoading(true);
    setError(null);
    try {
      await onConfirm();
      onClose();
    } catch (e: any) {
      setError(`${e.message || "That did not work."} Try again.`);
      setLoading(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={() => { if (!loading) onClose(); }}>
      <div ref={box} className="confirm-box" role="alertdialog" aria-modal="true"
           aria-labelledby={titleId} aria-describedby={messageId} onClick={(e) => e.stopPropagation()}>
        <h3 className="confirm-title" id={titleId}>{title}</h3>
        <p className="confirm-message" id={messageId}>{message}</p>
        {error && <p className="confirm-error" role="alert">{error}</p>}
        <div className="confirm-actions">
          <button ref={cancelBtn} className="confirm-btn cancel" onClick={onClose} disabled={loading}>
            {cancelLabel}
          </button>
          <button
            className={`confirm-btn ${danger ? "danger" : "primary"}`}
            onClick={handleConfirm}
            disabled={loading}
          >
            {loading ? "Working…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
