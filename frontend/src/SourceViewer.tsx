import { useEffect, useRef } from "react";
import { TextSlice } from "./api";
import { secUrl } from "./leases";

type Props = { docId: string; slice: TextSlice | null; error: string; onClose: () => void };

/** The cited text in its surroundings. A native dialog: Escape closes it and focus returns. */
export function SourceViewer({ docId, slice, error, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
  }, []);
  const filing = slice?.url ? secUrl(slice.url) : null;
  return (
    <dialog ref={dialog} className="viewer" onClose={onClose} aria-label={`Source text from ${docId}`}>
      <div className="row">
        <strong>Source: {docId}</strong>
        {filing && (
          <a href={filing} target="_blank" rel="noreferrer">
            open original filing
          </a>
        )}
        <button type="button" className="secondary push" onClick={() => dialog.current?.close()}>
          Close
        </button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {!slice && !error && <p className="muted">Loading…</p>}
      {slice && (
        <pre>
          {slice.before}
          <mark>{slice.match}</mark>
          {slice.after}
        </pre>
      )}
    </dialog>
  );
}
