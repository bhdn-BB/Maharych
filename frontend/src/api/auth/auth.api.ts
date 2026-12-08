import { apiFetch } from "@/lib/fetch";

export type RegisterResult = { verificationRequired: boolean };

async function errorMessage(res: Response, fallback: string) {
  const data = await res.json().catch(() => ({}));
  return (data as { error?: string }).error || fallback;
}

export const authApi = {
  // 202 means the account waits for the emailed code; 201 means it is ready to sign in.
  register: async (
    email: string,
    password: string,
  ): Promise<RegisterResult> => {
    const res = await apiFetch("/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });

    if (!res.ok)
      throw new Error(await errorMessage(res, "Registration failed"));

    const data = await res.json().catch(() => ({}));
    return { verificationRequired: data?.verification_required === true };
  },

  resendCode: async (email: string): Promise<void> => {
    const res = await apiFetch("/auth/resend-code", {
      method: "POST",
      body: JSON.stringify({ email }),
    });

    if (!res.ok)
      throw new Error(await errorMessage(res, "Could not send a new code"));
  },
};
