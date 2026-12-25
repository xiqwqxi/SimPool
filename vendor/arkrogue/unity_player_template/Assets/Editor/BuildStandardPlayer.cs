using System;
using System.IO;
using UnityEditor;
using UnityEditor.Build.Reporting;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class BuildStandardPlayer
{
    public static void Build()
    {
        if (Application.unityVersion != "2021.3.39f1")
            throw new InvalidOperationException("Build with Unity 2021.3.39f1.");

        var output = Environment.GetEnvironmentVariable("ARKROGUE_UNITY_OUTPUT");
        if (string.IsNullOrEmpty(output))
            throw new InvalidOperationException("Set ARKROGUE_UNITY_OUTPUT.");

        const string scenePath = "Assets/Scenes/Empty.unity";
        EditorSceneManager.OpenScene(scenePath);
        PlayerSettings.productName = "ArkRogue Unity Runtime";
        PlayerSettings.companyName = "ArkRogue Contributors";
        PlayerSettings.SetScriptingBackend(BuildTargetGroup.Standalone, ScriptingImplementation.IL2CPP);
        var report = BuildPipeline.BuildPlayer(new BuildPlayerOptions {
            scenes = new[] { scenePath },
            locationPathName = Path.Combine(output, "ArkRogueUnityRuntime.exe"),
            target = BuildTarget.StandaloneWindows64,
            options = BuildOptions.StrictMode
        });

        if (report.summary.result != BuildResult.Succeeded)
            throw new InvalidOperationException($"Unity build result: {report.summary.result}");
    }
}
