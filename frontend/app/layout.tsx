import type { Metadata, Viewport } from "next";
import "@fontsource-variable/public-sans";
import "./globals.css";
import Shell from "@/components/Shell";

export const metadata: Metadata = {
  title: "The Bench: trade debate desk",
  description: "Three AI agents argue every stock, futures and options trade before you take it.",
};

export const viewport: Viewport = { themeColor: "#0a9b6c" };

// Sets light/dark before the first paint so the page never flashes the wrong theme.
const THEME = `try{var t=localStorage.getItem("desk.theme");if(!t)t=matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light";document.documentElement.dataset.theme=t}catch(e){}`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME }} />
      </head>
      <body>
        <Shell>{children}</Shell>
      </body>
    </html>
  );
}
