import type { MetadataRoute } from "next";

// Makes the site installable as an app (Android, Windows, macOS Chrome/Edge; iPhone via Share > Add to Home Screen)
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "The Bench: trade debate desk",
    short_name: "The Bench",
    description: "Contracts that fit your budget, their odds of reaching your target, and three agents arguing every trade.",
    start_url: "/",
    scope: "/",
    display: "standalone",
    orientation: "portrait-primary",
    background_color: "#13233b",
    theme_color: "#13233b",
    categories: ["finance", "productivity"],
    icons: [
      { src: "/icon-192.png", sizes: "192x192", type: "image/png" },
      { src: "/icon-512.png", sizes: "512x512", type: "image/png" },
      { src: "/icon-maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
    shortcuts: [
      { name: "Analyze a call", url: "/analyze", icons: [{ src: "/icon-192.png", sizes: "192x192" }] },
      { name: "Journal", url: "/journal", icons: [{ src: "/icon-192.png", sizes: "192x192" }] },
    ],
  };
}
