/**
 * This project currently is being stopped because of upcoming ESE exams for context understanding after the exams are over we will resume this project
 * currently we have a 12 phase development plan for FinInsight-AI and just now date - 8/11/26 we completed phase-7 and tested the TCS annual report using antigravity manual testing is not been done Today LAXMI PUJAN Day .Antigravity has provided the explaination of testing the TCS report so first task after resuming the project is to read and anaylse those and proceed further -remember you have to build this project production ready so you have to work accordinglyy
 * 
 * I'll share the backend development plan here -
 * 
 *
1. Phase 1 — Backend foundation
   Start here
   
   - FastAPI configuration
   - SQLAlchemy and Alembic
   - Supabase PostgreSQL connection
   - Pydantic Settings
   - Logging and exception handling
   - Basic health endpoint
2. Phase 2 — Authentication and security
   - Supabase JWT verification
   - User identification
   - Authorization dependencies
   - Ownership verification
   - CORS, rate limiting and input validation
3. Phase 3 — Database design
   - Define ORM models
   - Define relationships
   - Add constraints and indexes
   - Create Alembic migrations
   - Test database operations
4. Phase 4 — Storage and report management
   - Configure private Supabase Storage
   - Implement PDF upload
   - Implement report CRUD
   - Implement ownership checks
   - Implement report statuses
5. Phase 5 — Celery and Redis
   - Configure Redis broker
   - Configure Celery worker
   - Implement task dispatch
   - Implement retries and idempotency
   - Persist task status
6. Phase 6 — PDF processing
   - Text extraction
   - Financial page detection
   - Table extraction
   - Data cleaning
   - OCR fallback
   - Financial validation
7. Phase 7 — Financial analysis
   - Ratio calculations
   - Risk detection
   - Financial health scoring
   - Persist results
   - Write calculation tests
8. Phase 8 — Dashboard APIs
   - Summary endpoints
   - Financial indicators
   - Risk information
   - Recent reports
9. Phase 9 — RAG ingestion
   - Narrative text extraction
   - Chunking
   - Embedding generation
   - Pinecone indexing
   - Metadata and authorization filters
10. Phase 10 — AI chatbot
    - Chat sessions
    - Conversation persistence
    - Retrieval pipeline
    - Numerical data integration
    - LLM response generation
    - Source citations
11. Phase 11 — Chatbot guardrails and hardening
    - Prompt-injection protection
    - Input and output safety checks
    - Retrieval authorization
    - Grounded responses
    - Handling unsupported questions
    - Security and integration testing
12. Phase 12 — Production deployment
    - Docker optimization
    - CI/CD
    - Azure Container Apps
    - Azure Container Registry
    - Azure Key Vault
    - Monitoring and deployment verification

 */