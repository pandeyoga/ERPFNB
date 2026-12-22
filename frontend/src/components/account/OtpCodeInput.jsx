/** OtpCodeInput — kotak kode 6 digit aplikasi autentikator (2FA TOTP). Dipakai login, aktivasi & nonaktifkan 2FA.
 *  `onComplete` dipanggil saat 6 digit terisi (mis. kirim otomatis). Tempel (paste) kode utuh didukung input-otp. */
import { REGEXP_ONLY_DIGITS } from "input-otp";
import { InputOTP, InputOTPGroup, InputOTPSlot } from "@/components/ui/input-otp";

export const OTP_LENGTH = 6;

export default function OtpCodeInput({ value, onChange, onComplete, disabled, autoFocus, testId, id, ariaLabel }) {
  return (
    <InputOTP
      id={id}
      maxLength={OTP_LENGTH}
      pattern={REGEXP_ONLY_DIGITS}
      inputMode="numeric"
      value={value}
      onChange={(v) => onChange?.(v.replace(/\D/g, ""))}
      onComplete={onComplete}
      disabled={disabled}
      autoFocus={autoFocus}
      aria-label={ariaLabel || "Kode 6 digit dari aplikasi autentikator"}
      data-testid={testId}
    >
      <InputOTPGroup>
        {Array.from({ length: OTP_LENGTH }, (_, i) => (
          <InputOTPSlot key={i} index={i} className="h-10 w-10 text-base tabular-nums bg-background" />
        ))}
      </InputOTPGroup>
    </InputOTP>
  );
}
