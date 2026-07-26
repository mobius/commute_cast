import { timingSafeEqual } from "node:crypto";

function safeEqual(actual: string, expected: string) {
  const left = Buffer.from(actual);
  const right = Buffer.from(expected);
  return left.length === right.length && timingSafeEqual(left, right);
}

export function isAuthorized(request: Request, secretName: "UPLOAD_SECRET" | "COMMUTECAST_ACCESS_TOKEN") {
  const expected = process.env[secretName];
  if (!expected) return secretName === "COMMUTECAST_ACCESS_TOKEN";
  const bearer = request.headers.get("authorization")?.replace(/^Bearer\s+/i, "") ?? "";
  return safeEqual(bearer, expected);
}
