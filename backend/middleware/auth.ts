import { NextFunction, Request, Response } from "express";
import { catchAsyncError } from "./catchAsyncError";
import ErrorHandler from "../utils/ErrorHandler";
import jwt, { JwtPayload } from 'jsonwebtoken';
import { Iuser } from "../interfaces/user.interface";

const readAccessToken = (req: Request): string | undefined =>
    req.cookies?.access_token ||
    req.headers.authorization?.replace('Bearer ', '') ||
    req.body?.access_token;

// Returns an error for a token that is present but unusable; sets req.user otherwise.
const verifyAccessToken = (req: Request, accessToken: string): ErrorHandler | null => {
    try {
        const decodedToken = jwt.verify(accessToken, process.env.ACCESS_TOKEN_SECRET!) as JwtPayload;
        if (!decodedToken || !decodedToken.id) return new ErrorHandler(401, "Access token is not valid");
        req.user = {
            id: decodedToken.id,
            email: decodedToken.email,
            role: decodedToken.role,
        } as Iuser;
        return null;
    } catch (error: any) {
        if (error.name === 'JsonWebTokenError') return new ErrorHandler(401, "Invalid access token");
        if (error.name === 'TokenExpiredError') return new ErrorHandler(401, "Access token expired. Please refresh your token");
        return new ErrorHandler(401, "Authentication failed");
    }
};

// Cookie (web), Authorization header or body (mobile).
export const isAuthenticated = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
    const accessToken = readAccessToken(req);
    if (!accessToken) return next(new ErrorHandler(401, "Please login using the access token"));
    const problem = verifyAccessToken(req, accessToken);
    return problem ? next(problem) : next();
})

// No token is anonymous; a bad or expired one is still 401, so the client refreshes instead of
// showing a logged-in viewer the logged-out page.
export const optionalAuth = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
    const accessToken = readAccessToken(req);
    if (!accessToken) return next();
    const problem = verifyAccessToken(req, accessToken);
    return problem ? next(problem) : next();
})

// checking this role has the access to that resources or not!
export const authorizedRoles = (...roles: string[]) => {
    return catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
        // check in the req.user -> role 
        if (!req?.user?.role) {
            return next(new ErrorHandler(403, "User role not found"));
        }

        // Admin has every permission.
        if (req.user.role === 'ADMIN') return next();

        if (!roles.includes(req.user.role)) {
            return next(new ErrorHandler(403, `Role ${req.user.role} is not allowed to access this resource`));
        }
        next();
    });
}