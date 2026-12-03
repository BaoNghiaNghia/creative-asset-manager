export const POD_SECTIONS = [
  { id: "overview", label: "Overview", description: "Production workflow and tools", icon: "M3 3h8v8H3zM13 3h8v8h-8zM3 13h8v8H3zM13 13h8v8h-8z" },
  { id: "orders", label: "Orders", description: "Prepare individual orders and print positions", icon: "M4 7h16v13H4zM8 7V4h8v3M4 12h16M9 15h6" },
  { id: "extract", label: "Extract Design", description: "Separate printed artwork from source photos", icon: "M8 4 4 4v4M16 4h4v4M4 16v4h4M20 16v4h-4M7 17 17 7M7 7h4v4H7z" },
  { id: "restore", label: "Restore Design", description: "Restore details without changing the source design", icon: "m3 21 15-15M14 4l6 6M4 5h4M6 3v4M18 17h4M20 15v4" },
  { id: "upscale", label: "Upscale 4K", description: "Batch 4K PNG, 300 DPI", icon: "M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5M4 4l6 6M20 20l-6-6" },
  { id: "personalization", label: "Personalization", description: "Record personalized artwork requirements", icon: "M4 5h16M12 5v15M8 20h8M4 5v3M20 5v3" },
  { id: "print-ready", label: "Print Ready", description: "Export transparent 4500 × 5400 PNG at 300 DPI", icon: "M7 8V3h10v5M7 17H4V9h16v8h-3M7 14h10v7H7zM16 11h1" },
  { id: "library", label: "Design Library", description: "Reuse approved master artwork", icon: "M4 4h4v16H4zM10 4h4v16h-4zM16 5l4-1 3 15-4 1z" },
  { id: "configuration", label: "Configuration", description: "Review available engines and print presets", icon: "M4 6h16M4 12h16M4 18h16M9 3v6M15 9v6M8 15v6" },
] as const;
export type PodSection = typeof POD_SECTIONS[number]["id"];
export function podHref(section: PodSection): string { return "/pod-production/" + section; }
export function podSectionForPath(path: string): PodSection | null {
  const clean = path.replace(/\/$/, "");
  if (clean === "/pod-production") return "orders";
  return POD_SECTIONS.find(section => clean === podHref(section.id))?.id ?? null;
}
