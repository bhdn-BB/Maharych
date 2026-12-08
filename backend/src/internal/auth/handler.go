package auth

import (
	"errors"
	"net/http"

	"github.com/gin-gonic/gin"
)

type Handler struct {
	svc *Service
}

func NewHandler(svc *Service) *Handler {
	return &Handler{svc: svc}
}

// Register godoc
// @Summary     Register a new user
// @Description Creates a user account with email and password. When email confirmation is enabled the
// @Description response is 202 without a token and a 6-digit code is emailed; confirm it with /auth/verify-email.
// @Tags        auth
// @Accept      json
// @Produce     json
// @Param       body body     AuthRequest true "Registration credentials"
// @Success     201  {object} AuthResponse
// @Success     202  {object} VerificationRequiredResponse
// @Failure     400  {object} map[string]string
// @Failure     409  {object} map[string]string
// @Failure     502  {object} map[string]string
// @Router      /auth/register [post]
func (h *Handler) Register(c *gin.Context) {
	var req AuthRequest
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid email or password"})
		return
	}

	user, token, err := h.svc.Register(c.Request.Context(), req.Email, req.Password)
	if err != nil {
		if errors.Is(err, ErrWeakPassword) {
			c.JSON(http.StatusBadRequest, gin.H{"error": ErrWeakPassword.Error()})
			return
		}
		if errors.Is(err, ErrEmailAlreadyRegistered) {
			c.JSON(http.StatusConflict, gin.H{"error": "email already registered"})
			return
		}
		if errors.Is(err, ErrMailDelivery) {
			c.JSON(http.StatusBadGateway, gin.H{"error": err.Error()})
			return
		}
		c.JSON(http.StatusInternalServerError, gin.H{"error": "failed to create user"})
		return
	}

	if token == "" {
		c.JSON(http.StatusAccepted, VerificationRequiredResponse{VerificationRequired: true, Email: user.Email})
		return
	}

	c.JSON(http.StatusCreated, AuthResponse{
		User:  UserResponse{ID: user.ID, Email: user.Email},
		Token: token,
	})
}

// Login godoc
// @Summary     Login
// @Description Authenticates a user with email and password. An unconfirmed account gets 403 with
// @Description code "email_not_confirmed" and a new verification code is emailed (at most once a minute).
// @Tags        auth
// @Accept      json
// @Produce     json
// @Param       body body     AuthRequest true "Login credentials"
// @Success     200  {object} AuthResponse
// @Failure     400  {object} map[string]string
// @Failure     401  {object} map[string]string
// @Failure     403  {object} ErrorResponse
// @Failure     502  {object} map[string]string
// @Router      /auth/login [post]
func (h *Handler) Login(c *gin.Context) {
	var req AuthRequest
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid email or password"})
		return
	}

	user, token, err := h.svc.Login(c.Request.Context(), req.Email, req.Password)
	if err != nil {
		if errors.Is(err, ErrInvalidCredentials) {
			c.JSON(http.StatusUnauthorized, gin.H{"error": "invalid credentials"})
			return
		}
		if errors.Is(err, ErrEmailUnconfirmed) {
			c.JSON(http.StatusForbidden, ErrorResponse{Error: err.Error(), Code: "email_not_confirmed"})
			return
		}
		if errors.Is(err, ErrMailDelivery) {
			c.JSON(http.StatusBadGateway, gin.H{"error": err.Error()})
			return
		}
		c.JSON(http.StatusInternalServerError, gin.H{"error": "login failed"})
		return
	}

	c.JSON(http.StatusOK, AuthResponse{
		User:  UserResponse{ID: user.ID, Email: user.Email},
		Token: token,
	})
}

// GoogleAuth godoc
// @Summary     Authenticate with Google
// @Description Verifies a Google ID token and returns a backend JWT. Creates the user if new, or links to an existing account by email.
// @Tags        auth
// @Accept      json
// @Produce     json
// @Param       body body     GoogleAuthRequest true "Google ID token"
// @Success     200  {object} AuthResponse
// @Failure     400  {object} map[string]string
// @Failure     401  {object} map[string]string
// @Failure     503  {object} map[string]string
// @Router      /auth/google [post]
func (h *Handler) GoogleAuth(c *gin.Context) {
	var req GoogleAuthRequest
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "id_token is required"})
		return
	}

	user, token, err := h.svc.GoogleAuth(c.Request.Context(), req.IDToken)
	if err != nil {
		if errors.Is(err, ErrGoogleDisabled) {
			c.JSON(http.StatusServiceUnavailable, gin.H{"error": err.Error()})
			return
		}
		if errors.Is(err, ErrInvalidGoogleToken) || errors.Is(err, ErrInvalidTokenClaims) || errors.Is(err, ErrEmailNotVerified) {
			c.JSON(http.StatusUnauthorized, gin.H{"error": err.Error()})
			return
		}
		c.JSON(http.StatusInternalServerError, gin.H{"error": "failed to authenticate"})
		return
	}

	c.JSON(http.StatusOK, AuthResponse{
		User:  UserResponse{ID: user.ID, Email: user.Email},
		Token: token,
	})
}

// VerifyEmail godoc
// @Summary     Confirm email address
// @Description Confirms the account with the emailed 6-digit code and signs in. The password is required
// @Description as well. A code expires in 10 minutes and allows 5 attempts.
// @Tags        auth
// @Accept      json
// @Produce     json
// @Param       body body     VerifyEmailRequest true "Email, password and code"
// @Success     200  {object} AuthResponse
// @Failure     400  {object} ErrorResponse
// @Failure     401  {object} map[string]string
// @Router      /auth/verify-email [post]
func (h *Handler) VerifyEmail(c *gin.Context) {
	var req VerifyEmailRequest
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(http.StatusBadRequest, ErrorResponse{Error: "enter the 6-digit code", Code: "invalid_code"})
		return
	}

	user, token, err := h.svc.VerifyEmail(c.Request.Context(), req.Email, req.Password, req.Code)
	if err != nil {
		if errors.Is(err, ErrInvalidCredentials) {
			c.JSON(http.StatusUnauthorized, gin.H{"error": "invalid credentials"})
			return
		}
		if errors.Is(err, ErrInvalidCode) {
			c.JSON(http.StatusBadRequest, ErrorResponse{Error: err.Error(), Code: "invalid_code"})
			return
		}
		c.JSON(http.StatusInternalServerError, gin.H{"error": "failed to confirm email"})
		return
	}

	c.JSON(http.StatusOK, AuthResponse{
		User:  UserResponse{ID: user.ID, Email: user.Email},
		Token: token,
	})
}

// ResendCode godoc
// @Summary     Resend verification code
// @Description Emails a new code to an unconfirmed account, at most once a minute. Answers 202 for any
// @Description address so it does not reveal which emails are registered.
// @Tags        auth
// @Accept      json
// @Produce     json
// @Param       body body     ResendCodeRequest true "Email"
// @Success     202  {object} map[string]string
// @Failure     400  {object} map[string]string
// @Failure     502  {object} map[string]string
// @Router      /auth/resend-code [post]
func (h *Handler) ResendCode(c *gin.Context) {
	var req ResendCodeRequest
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid email"})
		return
	}
	if err := h.svc.ResendCode(c.Request.Context(), req.Email); err != nil {
		if errors.Is(err, ErrMailDelivery) {
			c.JSON(http.StatusBadGateway, gin.H{"error": err.Error()})
			return
		}
		c.JSON(http.StatusInternalServerError, gin.H{"error": "failed to send code"})
		return
	}
	c.JSON(http.StatusAccepted, gin.H{"status": "sent"})
}
