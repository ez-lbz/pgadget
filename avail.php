<?php
// availability filter (FUGIO C1): keep only classes the real autoloader can load
list(, $autoload, $db, $out) = $argv;
require $autoload;
$keep = 0; $tot = 0;
$fo = fopen($out, 'w');
foreach (file($db) as $line) {
    $r = json_decode($line, true);
    if (!$r) continue;
    $tot++;
    $fq = $r['fqcn'];
    $ok = false;
    try { $ok = class_exists($fq) || interface_exists($fq) || (function_exists('enum_exists') && enum_exists($fq)) || trait_exists($fq); } catch (\Throwable $e) { $ok = false; }
    if ($ok) { fwrite($fo, $line); $keep++; }
}
fprintf(STDERR, "available=%d/%d\n", $keep, $tot);
