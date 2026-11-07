import type { Metadata } from "next";
import "@fontsource-variable/newsreader";
import "@fontsource-variable/public-sans";
import "./globals.css";
import Shell from "@/components/Shell";

export const metadata: Metadata = {
  title: "The Bench: trade debate desk",
  description: "Three AI agents argue every stock, futures and options trade before you take it.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <Shell>{children}</Shell>
      </body>
    </html>
  );
}
