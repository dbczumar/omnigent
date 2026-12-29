import { useCallback, useState } from "react";
import { createPortal } from "react-dom";
import { useIsMobileViewport } from "@/hooks/useIsMobileViewport";
import { PHONE_SOLID_SURFACE } from "@/lib/phoneSolidSurface";
import { cn } from "@/lib/utils";
import { OmniGlassSurface } from "./OmniGlassSurface";

/** A phone menu's solid backing, kept outside its scrolling content when Radix provides a wrapper. */
export function MobileMenuGlassSurface() {
  const isMobile = useIsMobileViewport();
  const [placement, setPlacement] = useState<{ target: HTMLElement | null; radius: number }>({
    target: null,
    radius: 12,
  });
  const registerSurface = useCallback((element: HTMLSpanElement | null) => {
    const content = element?.parentElement;
    if (!content) return;
    const wrapper = content.parentElement;
    setPlacement({
      target: wrapper?.hasAttribute("data-radix-popper-content-wrapper") ? wrapper : null,
      radius: Number.parseFloat(getComputedStyle(content).borderTopLeftRadius) || 12,
    });
  }, []);
  if (!isMobile) return null;
  const surface = (
    <OmniGlassSurface
      variant="menu"
      borderRadius={placement.radius}
      className={cn("mobile-menu-glass-layer -z-10", PHONE_SOLID_SURFACE)}
    />
  );
  return (
    <>
      <span ref={registerSurface} hidden />
      {placement.target ? createPortal(surface, placement.target) : surface}
    </>
  );
}
