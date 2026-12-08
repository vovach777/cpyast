export type CompileRequest = {
  source: string;
  run: boolean;
  trap: boolean;
  noAsan: boolean;
  mlong: number;
  stdin: string;
};

export type CompileResult = {
  ok: boolean;
  python: string;
  compileError: string;
  exitCode: number | null;
  stdout: string;
  stderr: string;
  functions: string[];
};
