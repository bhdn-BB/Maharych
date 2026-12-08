# Interview module design

The HTTP, WebSocket and gRPC contracts are shared by the services; the patterns below need no separate databases or command bus.

## CQRS in the interview module

`backend/src/internal/interview` splits operations by the CQRS principle at the code level:

- `Commands` (`commands.go`) starts, ends and deletes interviews; `CommandRepository` provides the persistence and state checks these actions need.
- `Queries` (`queries.go`) reads one interview or the list; `QueryRepository` has no write methods.
- `Service` keeps the interface used by the handlers and builds both parts from one PostgreSQL adapter. This is a logical split, not separate data models or replicas.
- The owner check stays inside the repository query. Ending is asynchronous: `Commands.End` sets the status `finalizing` and publishes the request to RabbitMQ through `Finisher` (`finisher.go`); `HandleFinished` stores the terminal status.

The split follows the single-responsibility and interface-segregation principles of SOLID: a reader does not get write operations. The `feedback` module depends only on the interview read it needs (dependency inversion), and the repository hides storage details (Repository / GRASP Information Expert). Other modules keep their existing structure; patterns are applied where they help, not everywhere.
