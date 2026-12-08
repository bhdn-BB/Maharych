import { useState } from "react";
import { Loader2, MailCheck } from "lucide-react";
import { REGEXP_ONLY_DIGITS } from "input-otp";
import { Button } from "@/components/ui/button";
import {
  InputOTP,
  InputOTPGroup,
  InputOTPSlot,
} from "@/components/ui/input-otp";
import { AuthFormError } from "./AuthFormError";

interface VerifyEmailStepProps {
  email: string;
  error: string;
  verifying: boolean;
  resending: boolean;
  cooldown: number;
  onVerify: (code: string) => void;
  onResend: () => void;
  onBack: () => void;
}

const CODE_LENGTH = 6;

export function VerifyEmailStep({
  email,
  error,
  verifying,
  resending,
  cooldown,
  onVerify,
  onResend,
  onBack,
}: VerifyEmailStepProps) {
  const [code, setCode] = useState("");
  const complete = code.length === CODE_LENGTH;

  return (
    <div>
      <div className="text-center mb-6">
        <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-primary/10 text-primary">
          <MailCheck className="h-6 w-6" />
        </div>
        <h1 className="text-2xl font-bold font-['Space_Grotesk']">
          Check your email
        </h1>
        <p className="text-muted-foreground mt-1">
          Enter the 6-digit code we sent to{" "}
          <span className="font-medium text-foreground">{email}</span>. It
          expires in 10 minutes.
        </p>
      </div>

      <AuthFormError error={error} />

      <form
        className="space-y-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (complete && !verifying) onVerify(code);
        }}
      >
        <div className="flex justify-center">
          <InputOTP
            maxLength={CODE_LENGTH}
            pattern={REGEXP_ONLY_DIGITS}
            value={code}
            onChange={setCode}
            onComplete={onVerify}
            autoFocus
            aria-label="Verification code"
          >
            <InputOTPGroup>
              {Array.from({ length: CODE_LENGTH }, (_, index) => (
                <InputOTPSlot
                  key={index}
                  index={index}
                  className="h-12 w-11 text-lg"
                />
              ))}
            </InputOTPGroup>
          </InputOTP>
        </div>

        <Button
          type="submit"
          disabled={!complete || verifying}
          className="w-full glow-button bg-primary hover:bg-primary/90 text-primary-foreground rounded-xl h-12 text-base font-medium"
        >
          {verifying ? <Loader2 className="w-5 h-5 animate-spin" /> : "Verify"}
        </Button>
      </form>

      <div className="mt-6 flex flex-col items-center gap-2 text-sm text-muted-foreground">
        <p>
          Didn&apos;t get it? Check your spam folder or{" "}
          <button
            type="button"
            onClick={onResend}
            disabled={cooldown > 0 || resending}
            className="text-primary hover:underline disabled:text-muted-foreground disabled:no-underline disabled:cursor-not-allowed"
          >
            {cooldown > 0 ? `resend in ${cooldown}s` : "resend the code"}
          </button>
        </p>
        <button
          type="button"
          onClick={onBack}
          className="text-primary hover:underline"
        >
          Use a different email
        </button>
      </div>
    </div>
  );
}
