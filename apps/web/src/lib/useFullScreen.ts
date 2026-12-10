"use client";

import { useCallback, useEffect, useRef, useState, type RefObject } from "react";

export interface FullScreen<T extends HTMLElement> {
  /** Attach to the element that should fill the screen. */
  ref: RefObject<T | null>;
  /** True while the element fills the screen, either way. */
  fullScreen: boolean;
  /** True when the browser refused real full screen and the element fills the window instead (style it `fixed inset-0`). */
  windowFull: boolean;
  toggle: () => Promise<void>;
}

/**
 * Full screen for one element: real full screen where the browser grants it; where it refuses (iPhone Safari,
 * embedded views) the element fills the browser window instead. Esc or toggle() leaves either.
 */
export function useFullScreen<T extends HTMLElement>(): FullScreen<T> {
  const ref = useRef<T>(null);
  const [nativeFull, setNativeFull] = useState(false);
  const [windowFull, setWindowFull] = useState(false);
  const fullScreen = nativeFull || windowFull;

  useEffect(() => {
    const onChange = () => setNativeFull(document.fullscreenElement !== null && document.fullscreenElement === ref.current);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setWindowFull(false);
    };
    document.addEventListener("fullscreenchange", onChange);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("fullscreenchange", onChange);
      window.removeEventListener("keydown", onKey);
    };
  }, []);

  const toggle = useCallback(async () => {
    if (fullScreen) {
      setWindowFull(false);
      if (document.fullscreenElement) await document.exitFullscreen().catch(() => undefined);
      return;
    }
    try {
      if (!document.fullscreenEnabled || !ref.current?.requestFullscreen) throw new Error("unsupported");
      // Some embedded browsers neither grant nor refuse the request: give it a moment, then fall back.
      await Promise.race([
        ref.current.requestFullscreen(),
        new Promise((_, reject) => setTimeout(() => reject(new Error("timeout")), 1200)),
      ]);
      if (!document.fullscreenElement) throw new Error("not granted");
    } catch {
      setWindowFull(true);
    }
  }, [fullScreen]);

  return { ref, fullScreen, windowFull, toggle };
}
