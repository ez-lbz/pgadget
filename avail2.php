<?php
// availability filter v2 (PFortifier-style autoload-faithful universe):
// read composer ClassLoader's maps WITHOUT triggering class loading.
list(, $vendorDir, $db, $out) = $argv;
$statics = glob(rtrim($vendorDir, '/') . '/composer/autoload_static.php');
if (!$statics) { fwrite(STDERR, "no autoload_static\n"); exit(1); }
require $statics[0];   // defines Composer\Autoload\ComposerStaticInit* with PUBLIC static arrays; no code executes
$cls = null;
foreach (get_declared_classes() as $c) {
    if (str_starts_with($c, 'Composer\\Autoload\\ComposerStaticInit')) { $cls = $c; break; }
}
if (!$cls) { fwrite(STDERR, "static class not found\n"); exit(1); }
$classMap = property_exists($cls, 'classMap') ? ($cls::$classMap ?: []) : [];
$psr4 = [];
if (property_exists($cls, 'prefixDirsPsr4')) {
    foreach (($cls::$prefixDirsPsr4 ?: []) as $pfx => $dirs) {
        $psr4[rtrim($pfx, '\\')] = (array)$dirs;
    }
}
$prefixes = [];
if (property_exists($cls, 'prefixesPsr0')) {
    foreach (($cls::$prefixesPsr0 ?: []) as $pfx => $dirs) $prefixes[rtrim($pfx, '_')] = (array)$dirs;
}
$fb4 = property_exists($cls, 'fallbackDirsPsr4') ? (array)($cls::$fallbackDirsPsr4 ?: []) : [];
$fo = fopen($out, 'w');
$keep = 0; $tot = 0;
foreach (file($db) as $line) {
    $r = json_decode($line, true);
    if (!$r) continue;
    $tot++;
    $fq = ltrim($r['fqcn'], '\\');
    $ok = isset($classMap[$fq]);
    if (!$ok) {
        $dirs2 = $psr4;
        foreach ($fb4 as $d) { $dirs2[''] [] = $d; }
        foreach ($dirs2 as $pfx => $dirs) {
            if (str_starts_with($fq, $pfx)) {
                $rel = str_replace('\\', '/', substr($fq, strlen($pfx))) . '.php';
                foreach ($dirs as $d) { if (is_file($d . '/' . $rel)) { $ok = true; break 2; } }
            }
        }
    }
    if (!$ok) {
        foreach ($prefixes as $pfx => $dirs) {
            if (str_starts_with($fq, $pfx)) {
                $rel = str_replace('_', '/', substr($fq, strlen($pfx))) . '.php';
                foreach ($dirs as $d) { if (is_file($d . '/' . $rel)) { $ok = true; break 2; } }
            }
        }
    }
    if ($ok) { fwrite($fo, $line); $keep++; }
}
fprintf(STDERR, "autoload-mapped=%d/%d\n", $keep, $tot);
