import { PrismaClient } from '@prisma/client';

// One client per process: each PrismaClient opens its own pool (num_cpus * 2 + 1), so one per file
// exhausted Postgres's connections under load and could never share a transaction.
export const prisma = new PrismaClient({
  log: process.env.NODE_ENV === 'development' ? ['warn', 'error'] : ['error'],
});

export const connectDB = async (): Promise<void> => {
  await prisma.$connect();
};

export const disconnectDB = async (): Promise<void> => {
  await prisma.$disconnect();
};
