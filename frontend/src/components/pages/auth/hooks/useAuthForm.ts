import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { signIn } from "next-auth/react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { loginSchema, registerSchema } from "@/lib/auth-schemas";
import { authApi } from "@/api/auth/auth.api";
import type { FormValues } from "../types/auth.types";

export const RESEND_COOLDOWN_SECONDS = 60;

type Credentials = { email: string; password: string };

export function useAuthForm(mode: "login" | "register") {
  const router = useRouter();
  const isLogin = mode === "login";
  const schema = isLogin ? loginSchema : registerSchema;
  // Set while the account waits for the emailed code; the password stays in memory only.
  const [pending, setPending] = useState<Credentials | null>(null);
  const [cooldown, setCooldown] = useState(0);

  useEffect(() => {
    if (cooldown <= 0) return;
    const timer = setTimeout(() => setCooldown((s) => s - 1), 1000);
    return () => clearTimeout(timer);
  }, [cooldown]);

  const form = useForm<FormValues>({
    resolver: zodResolver(schema),
    defaultValues: {
      email: "",
      password: "",
      ...(isLogin ? {} : { confirmPassword: "" }),
    },
  });

  const finish = () => {
    router.push(isLogin ? "/dashboard" : "/profile");
  };

  const askForCode = (credentials: Credentials) => {
    setPending(credentials);
    setCooldown(RESEND_COOLDOWN_SECONDS);
    toast.success(`We sent a 6-digit code to ${credentials.email}`);
  };

  const mutation = useMutation({
    mutationFn: async (values: FormValues): Promise<"done" | "code"> => {
      const credentials = { email: values.email, password: values.password };
      if (!isLogin) {
        const { verificationRequired } = await authApi.register(
          credentials.email,
          credentials.password,
        );
        if (verificationRequired) {
          askForCode(credentials);
          return "code";
        }
      }

      const result = await signIn("credentials", {
        ...credentials,
        redirect: false,
      });

      if (result?.code === "email_not_confirmed") {
        askForCode(credentials);
        return "code";
      }
      if (result?.error) {
        throw new Error(
          isLogin
            ? "Invalid email or password"
            : "Sign in failed after registration",
        );
      }
      return "done";
    },
    onSuccess: (outcome) => {
      if (outcome !== "done") return;
      if (!isLogin) toast.success("Account created successfully!");
      finish();
    },
  });

  const verification = useMutation({
    mutationFn: async (code: string) => {
      if (!pending) throw new Error("Start again");
      const result = await signIn("credentials", {
        ...pending,
        code,
        redirect: false,
      });
      if (result?.code === "invalid_code") {
        throw new Error(
          "The code is invalid or expired. Check it or request a new one.",
        );
      }
      if (result?.error) throw new Error("Could not confirm the email address");
    },
    onSuccess: () => {
      toast.success("Email confirmed");
      finish();
    },
  });

  const resend = useMutation({
    mutationFn: async () => {
      if (!pending) return;
      await authApi.resendCode(pending.email);
    },
    onSuccess: () => {
      setCooldown(RESEND_COOLDOWN_SECONDS);
      toast.success("A new code is on its way");
    },
  });

  const reset = () => {
    setPending(null);
    verification.reset();
    resend.reset();
  };

  return {
    form,
    error: mutation.error?.message ?? "",
    loading: mutation.isPending,
    isLogin,
    onSubmit: (values: FormValues) => mutation.mutate(values),
    verification: {
      email: pending?.email ?? null,
      error: verification.error?.message ?? resend.error?.message ?? "",
      verifying: verification.isPending,
      resending: resend.isPending,
      cooldown,
      verify: (code: string) => verification.mutate(code),
      resend: () => resend.mutate(),
      back: reset,
    },
  };
}
