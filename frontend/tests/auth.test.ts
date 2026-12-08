import { beforeEach, expect, it, vi } from "vitest";

type Callbacks = {
  authorized: (args: {
    auth?: { user?: object; backendToken?: string };
    request: { nextUrl: { pathname: string } };
  }) => boolean;
  jwt: (args: {
    token: Record<string, unknown>;
    account?: { provider: string; id_token?: string };
  }) => Promise<Record<string, unknown>>;
};
type Authorize = (credentials: Record<string, unknown>) => Promise<unknown>;
const captured = vi.hoisted(() => ({
  callbacks: null as unknown as Callbacks,
  authorize: null as unknown as Authorize,
}));
vi.mock("next-auth", () => ({
  CredentialsSignin: class extends Error {
    code = "credentials";
  },
  default: (config: {
    callbacks: Callbacks;
    providers: { authorize?: Authorize }[];
  }) => {
    captured.callbacks = config.callbacks;
    captured.authorize = config.providers.find((p) => p.authorize)!.authorize!;
    return {};
  },
}));
vi.mock("next-auth/providers/credentials", () => ({
  default: (config: unknown) => config,
}));
vi.mock("next-auth/providers/google", () => ({
  default: (config: unknown) => config,
}));
vi.mock("@/lib/fetch", () => ({ apiFetch: vi.fn() }));
import { apiFetch } from "@/lib/fetch";
import "@/auth";

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

function apiToken(expiresAt = Math.floor(Date.now() / 1000) + 3600) {
  return (
    "test-header." +
    btoa(JSON.stringify({ exp: expiresAt })).replace(/=+$/, "") +
    ".test-signature"
  );
}

it("rejects a Google browser session when Go rejects the token exchange", async () => {
  vi.mocked(apiFetch).mockResolvedValue(new Response("{}", { status: 401 }));
  await expect(
    captured.callbacks.jwt({
      token: {},
      account: { provider: "google", id_token: "test-token" },
    }),
  ).rejects.toThrow("could not create an API session");
});

it("rejects a missing Google ID token and a network failure", async () => {
  await expect(
    captured.callbacks.jwt({ token: {}, account: { provider: "google" } }),
  ).rejects.toThrow("ID token");
  vi.mocked(apiFetch).mockImplementation(async () => {
    throw new Error("offline");
  });
  const failure = await captured.callbacks
    .jwt({
      token: {},
      account: { provider: "google", id_token: "test-token" },
    })
    .then(
      () => null,
      (error: Error) => error.message,
    );
  expect(failure).toBe("Google sign-in could not create an API session");
});

it("requires an API token on protected pages", () => {
  const request = { nextUrl: { pathname: "/interview/id" } };
  expect(captured.callbacks.authorized({ auth: { user: {} }, request })).toBe(
    false,
  );
  expect(
    captured.callbacks.authorized({
      auth: { user: {}, backendToken: "test-api-token" },
      request,
    }),
  ).toBe(true);
});

it("uses the account and token returned by Go after a successful Google exchange", async () => {
  const issued = apiToken();
  vi.mocked(apiFetch).mockResolvedValue(
    new Response(
      JSON.stringify({
        user: { id: 7, email: "test@example.com" },
        token: issued,
      }),
      { status: 200 },
    ),
  );
  const token = await captured.callbacks.jwt({
    token: {},
    account: { provider: "google", id_token: "test-token" },
  });
  expect(token).toMatchObject({ backendToken: issued, userId: "7" });
});

it("expires the API capability when Go's JWT expires", async () => {
  const token = await captured.callbacks.jwt({
    token: { backendToken: apiToken(1), userId: "7" },
  });
  expect(token.backendToken).toBeUndefined();
  expect(token.userId).toBeUndefined();
});

it("rejects a successful HTTP exchange that returns a malformed API token", async () => {
  vi.mocked(apiFetch).mockResolvedValue(
    new Response(JSON.stringify({ user: { id: 7 }, token: "malformed" }), {
      status: 200,
    }),
  );
  await expect(
    captured.callbacks.jwt({
      token: {},
      account: { provider: "google", id_token: "test-token" },
    }),
  ).rejects.toThrow("current API token");
});

function jsonResponse(body: unknown, status: number) {
  return new Response(JSON.stringify(body), { status });
}

it("signs in with a password through /auth/login", async () => {
  vi.mocked(apiFetch).mockResolvedValue(
    jsonResponse({ user: { id: 3, email: "a@example.com" }, token: "t" }, 200),
  );
  const user = await captured.authorize({
    email: "a@example.com",
    password: "Secret-Password1",
  });
  expect(vi.mocked(apiFetch).mock.calls[0][0]).toBe("/auth/login");
  expect(user).toMatchObject({ id: "3", backendToken: "t" });
});

it("reports an unconfirmed email so the form can ask for the code", async () => {
  vi.mocked(apiFetch).mockResolvedValue(
    jsonResponse({ error: "x", code: "email_not_confirmed" }, 403),
  );
  await expect(
    captured.authorize({ email: "a@example.com", password: "p" }),
  ).rejects.toMatchObject({ code: "email_not_confirmed" });
});

it("confirms the email with the code through /auth/verify-email", async () => {
  vi.mocked(apiFetch).mockResolvedValue(
    jsonResponse({ user: { id: 3, email: "a@example.com" }, token: "t" }, 200),
  );
  await captured.authorize({
    email: "a@example.com",
    password: "Secret-Password1",
    code: " 123456 ",
  });
  const [path, init] = vi.mocked(apiFetch).mock.calls[0];
  expect(path).toBe("/auth/verify-email");
  expect(JSON.parse(String(init?.body))).toEqual({
    email: "a@example.com",
    password: "Secret-Password1",
    code: "123456",
  });
});

it("reports a wrong code and returns null for wrong credentials", async () => {
  vi.mocked(apiFetch).mockResolvedValueOnce(
    jsonResponse({ error: "x", code: "invalid_code" }, 400),
  );
  await expect(
    captured.authorize({ email: "a@example.com", password: "p", code: "1" }),
  ).rejects.toMatchObject({ code: "invalid_code" });
  vi.mocked(apiFetch).mockResolvedValueOnce(jsonResponse({ error: "x" }, 401));
  await expect(
    captured.authorize({ email: "a@example.com", password: "bad" }),
  ).resolves.toBeNull();
});
