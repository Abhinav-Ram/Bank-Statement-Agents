// A window onto the statement page, scrolled to the flagged row, with the row boxed.
// bbox is in the same units as page_width/page_height (origin top-left), so everything scales
// from the rendered width.
import { useEffect, useRef, useState } from "react";
import { API, type Location } from "../api/client";

export default function PageCrop({ stmtId, loc, height = 170 }: { stmtId: string; loc: Location; height?: number }) {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(0);
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setW(e.contentRect.width));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const src = `${API}/statements/${stmtId}/pages/${loc.page}?zoom=2`;
  if (!loc.bbox || !loc.page_width || !loc.page_height)
    return <a className="link text-sm" href={src} target="_blank" rel="noreferrer">Open page {loc.page}</a>;

  const [x0, y0, x1, y1] = loc.bbox;
  const k = w / loc.page_width;
  const pageH = loc.page_height * k;
  const yc = ((y0 + y1) / 2) * k;
  const off = Math.max(0, Math.min(yc - height / 2, pageH - height));
  const pad = 3;
  return (
    <div>
      <div ref={ref} className="relative overflow-hidden rounded-box border border-base-300 bg-white"
           style={{ height }}>
        {!loaded && <div className="skeleton absolute inset-0" />}
        {w > 0 && (
          <>
            <img src={src} alt={`Page ${loc.page}`} onLoad={() => setLoaded(true)}
                 style={{ width: w, transform: `translateY(${-off}px)` }} className="max-w-none select-none" />
            <div className="absolute border-2 border-error rounded pointer-events-none"
                 style={{ left: x0 * k - pad, top: y0 * k - off - pad,
                          width: (x1 - x0) * k + 2 * pad, height: (y1 - y0) * k + 2 * pad }} />
          </>
        )}
      </div>
      <div className="text-xs opacity-60 mt-1 flex justify-between">
        <span>Page {loc.page}, flagged row boxed in red</span>
        <a className="link" href={src} target="_blank" rel="noreferrer">Open full page</a>
      </div>
    </div>
  );
}
