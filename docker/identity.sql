-- Only the dedicated application role needs password access over the network.
\getenv app_password POSTGRES_PASSWORD
CREATE ROLE trace LOGIN PASSWORD :'app_password';
ALTER DATABASE trace OWNER TO trace;
ALTER ROLE postgres PASSWORD NULL;
