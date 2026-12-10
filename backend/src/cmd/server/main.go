package main

import (
	"context"
	"fmt"
	"log"
	"net/http"
	"os/signal"
	"syscall"
	"time"

	"maharych-api/src/internal/audio"
	"maharych-api/src/internal/auth"
	"maharych-api/src/internal/broker"
	"maharych-api/src/internal/config"
	"maharych-api/src/internal/database"
	"maharych-api/src/internal/feedback"
	"maharych-api/src/internal/grpcclient"
	"maharych-api/src/internal/health"
	"maharych-api/src/internal/interview"
	"maharych-api/src/internal/interviewoption"
	"maharych-api/src/internal/mail"
	"maharych-api/src/internal/middleware"
	"maharych-api/src/internal/profile"

	_ "maharych-api/docs"

	"github.com/gin-gonic/gin"
	swaggerFiles "github.com/swaggo/files"
	ginSwagger "github.com/swaggo/gin-swagger"
)

// @title       Maharych API
// @version     1.0
// @description Backend API for Maharych system

// @host     localhost:8080
// @BasePath /api/v1
func main() {
	cfg, err := config.Load()
	if err != nil {
		log.Fatalf("config: %v", err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, cfg, ":8080"); err != nil {
		log.Fatal(err)
	}
	log.Println("server exited")
}

// app is the wired API: its router and the long-lived resources it owns.
type app struct {
	router   *gin.Engine
	broker   *broker.Client
	aiCloser func()
	stop     context.CancelFunc
}

// close stops background consumers and releases the broker and AI connections.
func (a *app) close() {
	a.stop()
	if a.broker != nil {
		a.broker.Close()
	}
	if a.aiCloser != nil {
		a.aiCloser()
	}
}

// newApp connects to the database, wires every domain and registers the routes.
func newApp(cfg *config.Config) (*app, error) {
	db, err := database.Connect(cfg.DB.DSN())
	if err != nil {
		return nil, fmt.Errorf("database connection failed: %w", err)
	}

	if err := database.Migrate(db); err != nil {
		return nil, fmt.Errorf("database migration failed: %w", err)
	}

	database.Seed(db)

	aiClient, aiCloser, err := grpcclient.Connect(cfg.AIServiceGRPCAddr)
	if err != nil {
		log.Printf("warning: voice AI service unavailable: %v", err)
	}

	// Authentication domain runs in the same process as the public API.
	userRepo := auth.NewUserRepository(db)
	authSvc := auth.NewService(userRepo, cfg.JWTSecret, cfg.GoogleClientID)
	if cfg.SMTP.Enabled() {
		sender, err := mail.NewSMTP(cfg.SMTP.Host, cfg.SMTP.Port, cfg.SMTP.User, cfg.SMTP.Password, cfg.SMTP.From)
		if err != nil {
			if aiCloser != nil {
				aiCloser()
			}
			return nil, fmt.Errorf("smtp: %w", err)
		}
		authSvc.WithEmailVerification(auth.NewVerificationRepository(db), sender)
		log.Printf("email verification enabled, sending as %s", sender.From())
	} else {
		log.Printf("warning: SMTP is not configured; password accounts are not email-verified")
	}
	authHandler := auth.NewHandler(authSvc)

	// Interview Option domain
	optionRepo := interviewoption.NewRepository(db)
	optionSvc := interviewoption.NewService(optionRepo)
	optionHandler := interviewoption.NewHandler(optionSvc)

	// Candidate profile domain
	profileRepo := profile.NewRepository(db)
	profileSvc := profile.NewService(profileRepo)
	profileHandler := profile.NewHandler(profileSvc)
	resumeHandler := profile.NewResumeHandler(profile.NewResumeService(profile.NewResumeRepository(cfg.AIServiceHTTPURL)))

	// Interview domain
	interviewRepo := interview.NewRepository(db)
	var (
		brokerClient *broker.Client
		finisher     interview.Finisher
	)
	if cfg.RabbitMQURL != "" {
		brokerClient = broker.New(cfg.RabbitMQURL)
		finisher = interview.NewBrokerFinisher(brokerClient)
	} else {
		log.Printf("warning: RABBITMQ_URL is not set; ending interviews is disabled")
	}
	interviewSvc := interview.NewService(interviewRepo, profileSvc, optionRepo, finisher)
	appCtx, stopApp := context.WithCancel(context.Background())
	if brokerClient != nil {
		// Final interview status arrives from voice_ai as an "interview.finished" event.
		go brokerClient.Consume(appCtx, "backend.interview.finished", broker.FinishedKey, interviewSvc.HandleFinished)
	}
	aiReports := feedback.NewHTTPRepository(cfg.AIServiceHTTPURL)
	interviewSvc.WithPurger(aiReports)
	interviewHandler := interview.NewHandler(interviewSvc)
	feedbackHandler := feedback.NewHandler(interviewSvc, aiReports)

	// Audio domain
	startup := audio.NewStartupBuilder(userRepo, profileSvc, optionRepo)
	audioHandler := audio.NewHandler(interviewSvc, startup, aiClient, cfg.CORSOrigins)

	// Router
	r := gin.New()
	r.Use(gin.Recovery(), gin.LoggerWithFormatter(func(p gin.LogFormatterParams) string {
		return fmt.Sprintf("%s %s %d %s\n", p.Method, p.Request.URL.Path, p.StatusCode, p.Latency)
	}))
	r.Use(middleware.CORS(cfg.CORSOrigins))

	r.GET("/swagger/*any", ginSwagger.WrapHandler(swaggerFiles.Handler))

	v1 := r.Group("/api/v1")

	v1.GET("/health", health.Health)
	v1.GET("/interview-options", optionHandler.GetAll)
	v1.POST("/auth/register", authHandler.Register)
	v1.POST("/auth/login", authHandler.Login)
	v1.POST("/auth/google", authHandler.GoogleAuth)
	v1.POST("/auth/verify-email", authHandler.VerifyEmail)
	v1.POST("/auth/resend-code", authHandler.ResendCode)

	// Browsers cannot set WS headers: the socket is authenticated by a one-time ticket
	// obtained from the authorized POST /interviews/:id/audio-ticket below.
	v1.GET("/interviews/:id/audio", audioHandler.Stream)

	authorized := v1.Group("")
	authorized.Use(middleware.AuthRequired(cfg.JWTSecret))
	{
		authorized.POST("/interviews", interviewHandler.Start)
		authorized.GET("/voices/:voice/preview", audio.PreviewHandler(cfg.AIServiceHTTPURL))
		authorized.GET("/interviews", interviewHandler.List)
		authorized.GET("/profile", profileHandler.Get)
		authorized.PUT("/profile", profileHandler.Put)
		authorized.POST("/profile/resume/parse", resumeHandler.Parse)
		authorized.GET("/interviews/:id", interviewHandler.Get)
		authorized.DELETE("/interviews/:id", interviewHandler.Delete)
		authorized.GET("/interviews/:id/feedback", feedbackHandler.Get)
		authorized.GET("/interviews/:id/report.pdf", feedbackHandler.GetPDF)
		authorized.POST("/interviews/:id/end", interviewHandler.End)
		authorized.POST("/interviews/:id/audio-ticket", audioHandler.Ticket)
	}

	return &app{router: r, broker: brokerClient, aiCloser: aiCloser, stop: stopApp}, nil
}

// run serves the API on addr until ctx is cancelled, then shuts down gracefully.
func run(ctx context.Context, cfg *config.Config, addr string) error {
	a, err := newApp(cfg)
	if err != nil {
		return err
	}
	defer a.close()

	srv := &http.Server{
		Addr:              addr,
		Handler:           a.router,
		ReadHeaderTimeout: 10 * time.Second, // slowloris guard; hijacked WebSockets are unaffected
		IdleTimeout:       120 * time.Second,
		MaxHeaderBytes:    1 << 16,
	}

	failed := make(chan error, 1)
	go func() {
		if err := srv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			failed <- fmt.Errorf("server failed to start: %w", err)
		}
	}()

	select {
	case err := <-failed:
		return err
	case <-ctx.Done():
	}
	log.Println("shutting down server...")

	shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := srv.Shutdown(shutdownCtx); err != nil {
		log.Printf("server forced to shutdown: %v", err)
	}
	return nil
}
