"""Create an instrumented build copy at unique anchors in the pinned L475 sources."""

PATCHES = {
    "main.c": [
        ("#endif /* SENSING1_USE_USB_CDC */\n\n    for (;;)\n    {",
         "#endif /* SENSING1_USE_USB_CDC */\n#ifdef ENABLE_SWD_CONTROL\n"
         "    mt_swd_console(pcOutputString, sizeof(pcOutputString));\n#endif\n\n    for (;;)\n    {"),
        ("  RegisterCLICommands();", "  RegisterCLICommands();\n  mt_register_cli();"),
        ("    UpdateMotionAR=1;", "    mt_mark(MT_HAR_RELEASE, 0);\n    UpdateMotionAR=1;"),
        ("        UpdateMotionAR=0;", "        UpdateMotionAR=0;\n        mt_mark(MT_HAR_SERVICE, 0);"),
        ("      RunASCEvent = 1;", "      mt_mark(MT_ASC_RELEASE, 0);\n      RunASCEvent = 1;"),
        ("        RunASCEvent = 0;", "        RunASCEvent = 0;\n        mt_mark(MT_ASC_SERVICE, 0);"),
        ("  /* Copy first half of PCM_Buffer", "  mt_pcm(nb_samples, 0);\n  /* Copy first half of PCM_Buffer"),
        ("  /* Copy second half of PCM_Buffer", "  mt_pcm(nb_samples, 1);\n  /* Copy second half of PCM_Buffer"),
    ],
    "har_Processing.c": [
        ("      aiRun(aiHarAlgoNames[algo], aiHarAlgoCtx[algo],window_buffer,aiHarOut);",
         "      if (algo == HAR_IGN_IDX) mt_mark(MT_HAR_WINDOW_READY, 0);\n"
         "      aiRun(aiHarAlgoNames[algo], aiHarAlgoCtx[algo],window_buffer,aiHarOut);"),
    ],
    "asc_processing.c": [
        ("MelSpectrogramColumn(&S_MelSpectr, pBuffer, aColBuffer);",
         "MelSpectrogramColumn(&S_MelSpectr, pBuffer, aColBuffer);\n   mt_mark(MT_ASC_COLUMN_DONE, 0);"),
        ("    /* Convert to LogMel-scaled Spectrogram */",
         "    mt_mark(MT_ASC_WINDOW_READY, 0);\n    /* Convert to LogMel-scaled Spectrogram */"),
    ],
    "LinkerScript.ld": [
        ("  /DISCARD/ :", "  .mt_buffer (NOLOAD) : { KEEP(*(.mt_buffer)) } >SRAM2\n\n  /DISCARD/ :"),
    ],
}


def instrument(source, directory):
    if source.name not in PATCHES:
        return source
    text = source.read_text(encoding="latin-1")
    for old, new in PATCHES[source.name]:
        if text.count(old) != 1:
            raise ValueError("Expected a unique trace site in {} for {!r}".format(source, old))
        text = text.replace(old, new)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / source.name
    path.write_text(text, encoding="latin-1")
    return path
