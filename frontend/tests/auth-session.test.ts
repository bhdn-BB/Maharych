import { expect, it, vi } from "vitest";

type JwtArgs = {
  token: Record<string, unknown>;
  user?: { id?: string; backendToken?: string };
};
type Callbacks = {
  jwt: (args: JwtArgs) => Promise<Record<string, unknown>>;
  session: (args: {
    session: { user?: { id?: string }; backendToken?: string };
    token: Record<string, unknown>;
  }) => { user?: { id?: string }; backendToken?: string };
};

const captured = vi.hoisted(() => ({
  callbacks: null as unknown as Callbacks,
  handlers: { GET: () => "get", POST: () => "post" },
  auth: () => "auth",
}));
vi.mock("next-auth", () => ({
  CredentialsSignin: class extends Error {},
  default: (config: { callbacks: Callbacks }) => {
    captured.callbacks = config.callbacks;
    return {
      handlers: captured.handlers,
      auth: captured.auth,
      signIn: vi.fn(),
      signOut: vi.fn(),
    };
  },
}));
vi.mock("next-auth/providers/credentials", () => ({
  default: (c: unknown) => c,
}));
vi.mock("next-auth/providers/google", () => ({ default: (c: unknown) => c }));
vi.mock("@/lib/fetch", () => ({ apiFetch: vi.fn() }));

import { GET, POST } from "@/app/api/auth/[...nextauth]/route";
import { config, proxy } from "@/proxy";

function apiToken(expiresAt = Math.floor(Date.now() / 1000) + 3600) {
  return (
    "h." + btoa(JSON.stringify({ exp: expiresAt })).replace(/=+$/, "") + ".s"
  );
}

it("stores the API token and user id from a password sign-in", async () => {
  const token = await captured.callbacks.jwt({
    token: {},
    user: { id: "7", backendToken: apiToken() },
  });
  expect(token.userId).toBe("7");
  expect(token.backendToken).toBeTruthy();
});

it("rejects a sign-in whose API token is already expired", async () => {
  await expect(
    captured.callbacks.jwt({
      token: {},
      user: { id: "7", backendToken: apiToken(1) },
    }),
  ).rejects.toThrow("Sign-in did not produce a current API token");
  await expect(
    captured.callbacks.jwt({
      token: {},
      user: { id: "7", backendToken: "not-a-jwt" },
    }),
  ).rejects.toThrow();
  await expect(
    captured.callbacks.jwt({
      token: {},
      user: { id: "7", backendToken: "h.%%%.s" },
    }),
  ).rejects.toThrow();
});

it("copies the API token and user id into the browser session", () => {
  const session = captured.callbacks.session({
    session: { user: {} },
    token: { backendToken: "t", userId: "7" },
  });
  expect(session).toEqual({ user: { id: "7" }, backendToken: "t" });
  expect(
    captured.callbacks.session({ session: {}, token: { backendToken: "t" } }),
  ).toEqual({
    backendToken: "t",
  });
});

it("exposes the NextAuth route handlers and protects private pages", () => {
  expect(GET).toBe(captured.handlers.GET);
  expect(POST).toBe(captured.handlers.POST);
  expect(proxy).toBe(captured.auth);
  expect(config.matcher).toEqual([
    "/dashboard/:path*",
    "/setup/:path*",
    "/interview/:path*",
    "/profile/:path*",
  ]);
});
