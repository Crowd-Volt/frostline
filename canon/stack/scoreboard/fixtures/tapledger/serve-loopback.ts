// TapLedger API on loopback only (lab 4 L4-0107). The repo's server.ts calls Bun.serve({ port }) and Bun's default
// hostname is 0.0.0.0. This launcher pins every Bun.serve to 127.0.0.1 and then runs the unmodified server.ts.
const serve = Bun.serve.bind(Bun);
// @ts-ignore: replacing the method on the Bun namespace object
Bun.serve = (options: any) => serve({ ...options, hostname: '127.0.0.1' });
await import(process.env.TL_SERVER as string);
