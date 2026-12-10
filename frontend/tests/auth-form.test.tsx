// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  signIn: vi.fn(),
  register: vi.fn(),
  resendCode: vi.fn(),
  success: vi.fn(),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mocks.push }) }));
vi.mock("next-auth/react", () => ({ signIn: mocks.signIn }));
vi.mock("@/api/auth/auth.api", () => ({
  authApi: { register: mocks.register, resendCode: mocks.resendCode },
}));
vi.mock("sonner", () => ({
  toast: { success: mocks.success, error: vi.fn() },
}));

import { AuthForm } from "@/components/pages/auth/AuthForm";
import { VerifyEmailStep } from "@/components/pages/auth/components/VerifyEmailStep";
import {
  RESEND_COOLDOWN_SECONDS,
  useAuthForm,
} from "@/components/pages/auth/hooks/useAuthForm";

globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver;
document.elementFromPoint ??= () => null;

function Providers({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { mutations: { retry: false } },
  });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe("AuthForm", () => {
  it("validates and signs in with a password", async () => {
    mocks.signIn.mockResolvedValue({ ok: true });
    render(<AuthForm mode="login" />, { wrapper: Providers });
    expect(screen.getByText("Welcome back")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }));
    expect(await screen.findByText("Please enter a valid email")).toBeTruthy();

    fireEvent.change(screen.getByPlaceholderText("you@example.com"), {
      target: { value: "a@example.com" },
    });
    fireEvent.change(screen.getByPlaceholderText("Enter your password"), {
      target: { value: "secret" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }));
    await waitFor(() => expect(mocks.push).toHaveBeenCalledWith("/dashboard"));
    expect(mocks.signIn).toHaveBeenCalledWith("credentials", {
      email: "a@example.com",
      password: "secret",
      redirect: false,
    });
  });

  it("shows wrong credentials and offers Google sign-in", async () => {
    mocks.signIn.mockResolvedValue({ error: "CredentialsSignin" });
    render(<AuthForm mode="login" />, { wrapper: Providers });
    fireEvent.change(screen.getByPlaceholderText("you@example.com"), {
      target: { value: "a@example.com" },
    });
    fireEvent.change(screen.getByPlaceholderText("Enter your password"), {
      target: { value: "bad" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }));
    expect(await screen.findByText("Invalid email or password")).toBeTruthy();

    fireEvent.click(
      screen.getByRole("button", { name: /Continue with Google/ }),
    );
    expect(mocks.signIn).toHaveBeenLastCalledWith("google", {
      callbackUrl: "/profile",
    });
  });

  it("registers and switches to the e-mail code step", async () => {
    mocks.register.mockResolvedValue({ verificationRequired: true });
    render(<AuthForm mode="register" />, { wrapper: Providers });
    expect(screen.getByText("Create your account")).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText("you@example.com"), {
      target: { value: "new@example.com" },
    });
    fireEvent.change(
      screen.getByPlaceholderText("Min 8 chars, 1 uppercase, 1 number"),
      { target: { value: "Password1" } },
    );
    fireEvent.change(screen.getByPlaceholderText("Confirm your password"), {
      target: { value: "Password1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create Account" }));
    expect(await screen.findByText("Check your email")).toBeTruthy();
    expect(screen.getByText("new@example.com")).toBeTruthy();
    expect(
      screen.getByRole("button", {
        name: `resend in ${RESEND_COOLDOWN_SECONDS}s`,
      }),
    ).toBeTruthy();

    fireEvent.click(
      screen.getByRole("button", { name: "Use a different email" }),
    );
    expect(await screen.findByText("Create your account")).toBeTruthy();
  });
});

describe("useAuthForm", () => {
  it("registers without a code when verification is off", async () => {
    mocks.register.mockResolvedValue({ verificationRequired: false });
    mocks.signIn.mockResolvedValue({ ok: true });
    const { result } = renderHook(() => useAuthForm("register"), {
      wrapper: Providers,
    });
    act(() =>
      result.current.onSubmit({
        email: "a@example.com",
        password: "Password1",
      }),
    );
    await waitFor(() => expect(mocks.push).toHaveBeenCalledWith("/profile"));
    expect(mocks.success).toHaveBeenCalledWith("Account created successfully!");
  });

  it("reports a failed sign-in after registration", async () => {
    mocks.register.mockResolvedValue({ verificationRequired: false });
    mocks.signIn.mockResolvedValue({ error: "x" });
    const { result } = renderHook(() => useAuthForm("register"), {
      wrapper: Providers,
    });
    act(() =>
      result.current.onSubmit({
        email: "a@example.com",
        password: "Password1",
      }),
    );
    await waitFor(() =>
      expect(result.current.error).toBe("Sign in failed after registration"),
    );
  });

  it("asks an unconfirmed account for the code, verifies and resends it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.signIn.mockResolvedValueOnce({
      code: "email_not_confirmed",
      error: "x",
    });
    const { result } = renderHook(() => useAuthForm("login"), {
      wrapper: Providers,
    });
    act(() =>
      result.current.onSubmit({ email: "a@example.com", password: "secret" }),
    );
    await waitFor(() =>
      expect(result.current.verification.email).toBe("a@example.com"),
    );

    await act(async () => vi.advanceTimersByTime(1000));
    expect(result.current.verification.cooldown).toBe(
      RESEND_COOLDOWN_SECONDS - 1,
    );

    mocks.signIn.mockResolvedValueOnce({ code: "invalid_code", error: "x" });
    act(() => result.current.verification.verify("000000"));
    await waitFor(() =>
      expect(result.current.verification.error).toMatch(/invalid or expired/),
    );

    mocks.signIn.mockResolvedValueOnce({ error: "x" });
    act(() => result.current.verification.verify("111111"));
    await waitFor(() =>
      expect(result.current.verification.error).toBe(
        "Could not confirm the email address",
      ),
    );

    mocks.resendCode.mockResolvedValue(undefined);
    act(() => result.current.verification.resend());
    await waitFor(() =>
      expect(mocks.success).toHaveBeenCalledWith("A new code is on its way"),
    );
    expect(mocks.resendCode).toHaveBeenCalledWith("a@example.com");

    mocks.signIn.mockResolvedValueOnce({ ok: true });
    act(() => result.current.verification.verify("123456"));
    await waitFor(() => expect(mocks.push).toHaveBeenCalledWith("/dashboard"));
    expect(mocks.signIn).toHaveBeenLastCalledWith("credentials", {
      email: "a@example.com",
      password: "secret",
      code: "123456",
      redirect: false,
    });
    vi.useRealTimers();
  });

  it("refuses to verify or resend without a pending account", async () => {
    const { result } = renderHook(() => useAuthForm("login"), {
      wrapper: Providers,
    });
    act(() => result.current.verification.verify("123456"));
    await waitFor(() =>
      expect(result.current.verification.error).toBe("Start again"),
    );
    act(() => result.current.verification.resend());
    await waitFor(() =>
      expect(result.current.verification.resending).toBe(false),
    );
    expect(mocks.resendCode).not.toHaveBeenCalled();
  });
});

describe("VerifyEmailStep", () => {
  it("submits a complete code and allows resending after the cooldown", () => {
    const props = {
      email: "a@example.com",
      error: "",
      verifying: false,
      resending: false,
      onVerify: vi.fn(),
      onResend: vi.fn(),
      onBack: vi.fn(),
    };
    const { rerender } = render(<VerifyEmailStep {...props} cooldown={5} />);
    const verify = screen.getByRole("button", {
      name: "Verify",
    }) as HTMLButtonElement;
    expect(verify.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Verification code"), {
      target: { value: "123456" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(props.onVerify).toHaveBeenCalledWith("123456");

    rerender(<VerifyEmailStep {...props} cooldown={0} error="Wrong code" />);
    expect(screen.getByText("Wrong code")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "resend the code" }));
    expect(props.onResend).toHaveBeenCalled();
  });
});
