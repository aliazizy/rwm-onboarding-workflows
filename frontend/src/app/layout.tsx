import type { Metadata } from "next";
import { Suspense } from "react";
import { AssistantPanel } from "@/components/AssistantPanel";
import { AuthProvider } from "@/context/AuthContext";
import "@/styles/tokens.css";
import "@/styles/globals.css";

export const metadata: Metadata = {
  manifest: "/site.webmanifest",
  icons: { icon: [{ url: "/rwm-mark.svg", type: "image/svg+xml" }] },
  title: {
    default: "RWM · Your private workspace",
    template: "%s · RWM",
  },
  description:
    "A private, connected workspace for client onboarding, advisory relationships and intelligent guidance.",
};

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <Suspense fallback={<p role="status">Loading…</p>}>
          <AuthProvider>{children}<AssistantPanel /></AuthProvider>
        </Suspense>
      </body>
    </html>
  );
}
