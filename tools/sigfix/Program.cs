using System;
using System.IO;
using System.Reflection;
using System.Runtime.Loader;

namespace Sigfix;

internal static class Program
{
    private static int Main(string[] args)
    {
        if (args.Length != 3)
        {
            Console.Error.WriteLine("usage: sigfix <shadowbot-runtime-dir> <check|sign> <app-root>");
            return 2;
        }

        var runtimeDir = Path.GetFullPath(args[0]);
        var mode = args[1].Trim().ToLowerInvariant();
        var appRoot = Path.GetFullPath(args[2]);
        var robotDir = Path.Combine(appRoot, "xbot_robot");
        if (mode is not ("check" or "sign"))
        {
            Console.Error.WriteLine("unsupported mode");
            return 2;
        }
        if (!File.Exists(Path.Combine(robotDir, "package.json")) ||
            !File.Exists(Path.Combine(robotDir, "package.sigstore")))
        {
            Console.Error.WriteLine("package.json or package.sigstore is missing");
            return 2;
        }

        var context = new AssemblyLoadContext("shadowbot-sigfix", isCollectible: false);
        context.Resolving += (loadContext, name) =>
        {
            var candidate = Path.Combine(runtimeDir, name.Name + ".dll");
            return File.Exists(candidate) ? loadContext.LoadFromAssemblyPath(candidate) : null;
        };

        try
        {
            var runtime = context.LoadFromAssemblyPath(
                Path.Combine(runtimeDir, "ShadowBot.Runtime.dll"));
            var packageType = runtime.GetType("ShadowBot.Runtime.Packages.Package")
                ?? throw new InvalidOperationException("Package type is missing");
            var helperType = runtime.GetType("ShadowBot.Runtime.Packages.PackageHelper")
                ?? throw new InvalidOperationException("PackageHelper type is missing");
            var package = Activator.CreateInstance(
                packageType, BindingFlags.Public | BindingFlags.Instance, binder: null,
                args: new object?[] { appRoot, null, null, robotDir, false }, culture: null)
                ?? throw new InvalidOperationException("Package could not be created");
            var test = helperType.GetMethod("TestPackageSigstore",
                BindingFlags.Public | BindingFlags.Static)
                ?? throw new InvalidOperationException("TestPackageSigstore is missing");
            var write = helperType.GetMethod("WritePackageSigstore",
                BindingFlags.Public | BindingFlags.Static)
                ?? throw new InvalidOperationException("WritePackageSigstore is missing");

            var validBefore = false;
            try
            {
                validBefore = test.Invoke(null, new[] { package }) is true;
            }
            catch
            {
                validBefore = false;
            }

            if (mode == "check")
            {
                Console.WriteLine(validBefore ? "VALID" : "INVALID");
                return validBefore ? 0 : 4;
            }

            write.Invoke(null, new[] { package });
            var validAfter = test.Invoke(null, new[] { package }) is true;
            Console.WriteLine(validAfter ? "SIGNED" : "INVALID");
            return validAfter ? 0 : 4;
        }
        catch (Exception exception)
        {
            var error = exception is TargetInvocationException { InnerException: not null } wrapped
                ? wrapped.InnerException!
                : exception;
            Console.Error.WriteLine(error.GetType().FullName + ": " + error.Message);
            for (var inner = error.InnerException; inner is not null; inner = inner.InnerException)
            {
                Console.Error.WriteLine("inner " + inner.GetType().FullName + ": " + inner.Message);
            }
            return 1;
        }
    }
}
