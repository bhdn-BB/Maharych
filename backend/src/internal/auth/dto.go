package auth

type AuthRequest struct {
	Email    string `json:"email" binding:"required,email"`
	Password string `json:"password" binding:"required"`
}

type AuthResponse struct {
	User  UserResponse `json:"user"`
	Token string       `json:"token"`
}

type UserResponse struct {
	ID    uint   `json:"id"`
	Email string `json:"email"`
}

type GoogleAuthRequest struct {
	IDToken string `json:"id_token" binding:"required"`
}

// VerificationRequiredResponse is returned when the account must confirm its email first.
type VerificationRequiredResponse struct {
	VerificationRequired bool   `json:"verification_required"`
	Email                string `json:"email"`
}

type VerifyEmailRequest struct {
	Email    string `json:"email" binding:"required,email"`
	Password string `json:"password" binding:"required"`
	Code     string `json:"code" binding:"required,len=6,numeric"`
}

type ResendCodeRequest struct {
	Email string `json:"email" binding:"required,email"`
}

// ErrorResponse carries a message and, for flows the client must branch on, a stable code.
type ErrorResponse struct {
	Error string `json:"error"`
	Code  string `json:"code,omitempty"`
}
