"use client";

import { useEffect, useState } from "react";

/** Registers the service worker and offers "Install app" where the browser supports it (or explains iPhone steps). */
export function useInstall() {
  const [prompt, setPrompt] = useState<any>(null);
  const [installed, setInstalled] = useState(false);
  const [ios, setIos] = useState(false);
  useEffect(() => {
    const standalone = matchMedia("(display-mode: standalone)").matches || (navigator as any).standalone;
    setInstalled(!!standalone);
    setIos(/iphone|ipad|ipod/i.test(navigator.userAgent) && !standalone);
    const onPrompt = (e: Event) => { e.preventDefault(); setPrompt(e); };
    const onInstalled = () => { setInstalled(true); setPrompt(null); };
    window.addEventListener("beforeinstallprompt", onPrompt);
    window.addEventListener("appinstalled", onInstalled);
    return () => { window.removeEventListener("beforeinstallprompt", onPrompt); window.removeEventListener("appinstalled", onInstalled); };
  }, []);
  const install = async () => {
    if (prompt) { prompt.prompt(); await prompt.userChoice.catch(() => null); setPrompt(null); return; }
    if (ios) alert("On iPhone: tap the Share button in Safari, then 'Add to Home Screen'.");
  };
  return { canInstall: !installed && (!!prompt || ios), install };
}

/** Called once at the root (every page, including login), so the installed app opens fast and works offline. */
export function useServiceWorker() {
  useEffect(() => {
    if ("serviceWorker" in navigator && location.hostname !== "localhost") {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
  }, []);
}
