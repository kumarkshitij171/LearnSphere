import jwt from 'jsonwebtoken';
import { PrismaClient } from '@prisma/client';
import {
  createActivationToken,
  verifyToken,
  encryptedPassword,
  verifyPassword,
  hashToken,
  generateAccessToken,
  generateTokens,
  verifyAccessToken,
  verifyRefreshToken,
} from '../../services/user.service';

// The @prisma/client manual mock returns a shared singleton for every `new PrismaClient()`.
const prisma: any = new PrismaClient();

const baseUser: any = {
  id: 'user-1',
  email: 'jane@example.com',
  name: 'Jane Doe',
  role: 'user',
  isVerified: true,
  password: 'hash',
  courses: [],
  extended: null,
  createdAt: new Date(),
  updatedAt: new Date(),
};

describe('user.service - password hashing', () => {
  it('encrypts a password and verifies it round-trip', async () => {
    const hash = await encryptedPassword('Str0ng!Pass');
    expect(hash).not.toBe('Str0ng!Pass');
    expect(await verifyPassword('Str0ng!Pass', hash)).toBe(true);
  });

  it('rejects a wrong password', async () => {
    const hash = await encryptedPassword('Str0ng!Pass');
    expect(await verifyPassword('wrong', hash)).toBe(false);
  });
});

describe('user.service - hashToken', () => {
  it('returns a deterministic 64-char sha256 hex (not bcrypt)', () => {
    const h1 = hashToken('some.jwt.token');
    const h2 = hashToken('some.jwt.token');
    expect(h1).toBe(h2);
    expect(h1).toMatch(/^[a-f0-9]{64}$/);
    // bcrypt hashes start with $2; sha256 hex never does
    expect(h1.startsWith('$2')).toBe(false);
  });

  it('produces different hashes for different input', () => {
    expect(hashToken('a')).not.toBe(hashToken('b'));
  });
});

describe('user.service - access token', () => {
  it('mints an access token carrying id/email/role, signed with ACCESS_TOKEN_SECRET', () => {
    const token = generateAccessToken(baseUser);
    const decoded = jwt.verify(token, process.env.ACCESS_TOKEN_SECRET!) as any;
    expect(decoded.id).toBe(baseUser.id);
    expect(decoded.email).toBe(baseUser.email);
    expect(decoded.role).toBe(baseUser.role);
  });

  it('verifyAccessToken returns decoded for valid, null for invalid', () => {
    const token = generateAccessToken(baseUser);
    expect((verifyAccessToken(token) as any).id).toBe(baseUser.id);
    expect(verifyAccessToken('garbage')).toBeNull();
  });
});

describe('user.service - generateTokens', () => {
  beforeEach(() => {
    prisma.user.update.mockResolvedValue({});
  });

  it('returns access + refresh tokens and persists a hashed session', async () => {
    const { accessToken, refreshToken } = await generateTokens(baseUser, {
      userAgent: 'jest-agent',
      ip: '1.2.3.4',
    });

    expect(typeof accessToken).toBe('string');
    expect(typeof refreshToken).toBe('string');

    // refresh token is a valid JWT for this user
    const decodedRefresh = jwt.verify(refreshToken, process.env.REFRESH_TOKEN_SECRET!) as any;
    expect(decodedRefresh.id).toBe(baseUser.id);

    // session written with the SHA-256 hash of the refresh token (never the raw JWT)
    expect(prisma.user.update).toHaveBeenCalledTimes(1);
    const arg = prisma.user.update.mock.calls[0][0];
    const session = arg.data.extended.session;
    expect(session.refreshTokenHash).toBe(hashToken(refreshToken));
    expect(session.refreshTokenHash).not.toBe(refreshToken);
    expect(session.device).toEqual({ userAgent: 'jest-agent', ip: '1.2.3.4' });
    expect(typeof session.createdAt).toBe('string');

    // expiresAt is derived from the JWT exp claim
    const expectedExpiry = new Date(decodedRefresh.exp * 1000).toISOString();
    expect(session.expiresAt).toBe(expectedExpiry);
  });

  it('merges existing extended keys instead of clobbering them', async () => {
    const userWithExtended = { ...baseUser, extended: { theme: 'dark' } };
    await generateTokens(userWithExtended);
    const arg = prisma.user.update.mock.calls[0][0];
    expect(arg.data.extended.theme).toBe('dark');
    expect(arg.data.extended.session).toBeDefined();
  });

  it('defaults device fields to null when no context is given', async () => {
    await generateTokens(baseUser);
    const session = prisma.user.update.mock.calls[0][0].data.extended.session;
    expect(session.device).toEqual({ userAgent: null, ip: null });
  });
});

describe('user.service - refresh token verification', () => {
  it('verifyRefreshToken returns decoded for valid, null for invalid', () => {
    const token = jwt.sign({ id: 'user-1' }, process.env.REFRESH_TOKEN_SECRET!, {
      expiresIn: '7d',
    });
    expect((verifyRefreshToken(token) as any).id).toBe('user-1');
    expect(verifyRefreshToken('not-a-token')).toBeNull();
  });

  it('verifyRefreshToken rejects a token signed with the wrong secret', () => {
    const token = jwt.sign({ id: 'user-1' }, 'wrong_secret', { expiresIn: '7d' });
    expect(verifyRefreshToken(token)).toBeNull();
  });
});

describe('user.service - activation token', () => {
  it('createActivationToken returns a 6-digit code bound to the token by an HMAC, not a hash of the code', async () => {
    const { token, activationCode } = await createActivationToken(baseUser);
    expect(activationCode).toMatch(/^\d{6}$/);
    const decoded = jwt.verify(token, process.env.JWT_SECRET!) as any;
    expect(decoded.id).toBe(baseUser.id);
    expect(decoded.codeMac).toMatch(/^[a-f0-9]{64}$/);
    // nothing in the (readable) token lets its holder test guesses offline
    expect(decoded.activationCode).toBeUndefined();
    expect(JSON.stringify(decoded)).not.toContain(activationCode);
    const { createHash } = require('crypto');
    expect(decoded.codeMac).not.toBe(createHash('sha256').update(activationCode).digest('hex'));
  });

  it('codes are spread across the whole 6-digit space, zero-padded', async () => {
    const codes = new Set<string>();
    for (let i = 0; i < 200; i++) codes.add((await createActivationToken(baseUser)).activationCode);
    expect(codes.size).toBeGreaterThan(190);
    for (const c of codes) expect(c).toMatch(/^\d{6}$/);
  });

  it('verifyToken returns true for a matching otp and marks the user verified', async () => {
    prisma.user.update.mockResolvedValue({});
    const { token, activationCode } = await createActivationToken(baseUser);

    const ok = await verifyToken(token, activationCode);

    expect(ok).toBe(true);
    expect(prisma.user.update).toHaveBeenCalledWith({
      where: { id: baseUser.id },
      data: { isVerified: true },
    });
  });

  it('verifyToken returns false for a wrong otp', async () => {
    const { token, activationCode } = await createActivationToken(baseUser);
    const wrong = activationCode === '000000' ? '000001' : '000000';
    expect(await verifyToken(token, wrong)).toBe(false);
  });

  it("a code is only valid for the account it was issued to", async () => {
    const { activationCode } = await createActivationToken(baseUser);
    const other = await createActivationToken({ ...baseUser, id: 'someone-else' });
    expect(await verifyToken(other.token, activationCode)).toBe(activationCode === other.activationCode);
  });

  it('verifyToken returns false for a malformed token or a non-6-digit code', async () => {
    const { token } = await createActivationToken(baseUser);
    expect(await verifyToken('garbage', '123456')).toBe(false);
    expect(await verifyToken(token, '1234')).toBe(false);
    expect(await verifyToken(token, 'abcdef')).toBe(false);
  });
});

describe('user.service - development OTP bypass', () => {
  const realEnv = process.env.NODE_ENV;
  afterEach(() => { process.env.NODE_ENV = realEnv; });

  it.each(['test', 'production', undefined])('rejects 526829 when NODE_ENV is %p', async (nodeEnv) => {
    if (nodeEnv === undefined) delete process.env.NODE_ENV; else process.env.NODE_ENV = nodeEnv;
    const { token } = await createActivationToken(baseUser);
    expect(await verifyToken(token, '526829')).toBe(false);
    expect(prisma.user.update).not.toHaveBeenCalled();
  });

  it('accepts 526829 in development, for the account the token names', async () => {
    process.env.NODE_ENV = 'development';
    prisma.user.update.mockResolvedValue({});
    const { token } = await createActivationToken(baseUser);
    expect(await verifyToken(token, '526829')).toBe(true);
    expect(prisma.user.update).toHaveBeenCalledWith({ where: { id: baseUser.id }, data: { isVerified: true } });
  });

  it('still needs a valid activation token in development', async () => {
    process.env.NODE_ENV = 'development';
    expect(await verifyToken('garbage', '526829')).toBe(false);
  });
});

