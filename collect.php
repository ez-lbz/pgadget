<?php
// pgadget COLLECT: tokenizer-based gadget inventory (no external deps).
// usage: php collect.php <project_root> <out.jsonl>
// emits one JSON record per class: hierarchy + typed props + per-method call/prop/cb facts + method source.

const COERCE_FUNCS = ['file_exists','is_file','is_dir','filemtime','fileatime','filesize','realpath','stat','lstat','glob','md5_file','sha1_file','filetype','is_writable','is_readable'];

const STRING_FUNCS = ['sprintf','printf','vsprintf','str_replace','preg_replace','preg_match',
    'strpos','strrpos','strtolower','strtoupper','substr','explode','implode','trim','ltrim','rtrim',
    'md5','sha1','json_encode','urlencode','rawurlencode','number_format','str_pad','nl2br',
    'htmlspecialchars','strip_tags','strtr','wordwrap','lcfirst','ucfirst','basename','dirname','str_repeat'];

const FUNC_SINKS = [
    'system','exec','shell_exec','passthru','proc_open','popen','proc_terminate','pcntl_exec','escapeshellcmd',
    'call_user_func','call_user_func_array','array_map','create_function','assert','register_shutdown_function',
    'include','include_once','require','require_once',
    'file_put_contents','fwrite','fputs','fopen','copy','mkdir','touch','chmod','chown','symlink','link','rename',
    'unlink','rmdir',
    'file_get_contents','readfile','fgets','fread','gzopen','readgzfile','file','show_source','highlight_file',
];

$root = $argv[1];
$out = fopen($argv[2], 'w');
$files = new RecursiveIteratorIterator(new RecursiveDirectoryIterator($root, FilesystemIterator::SKIP_DOTS));
// pass 0: collect project-defined global function names
$fileList = [];
$funcNames = [];
foreach ($files as $f) {
    if (!in_array($f->getExtension(), ['php', 'inc'], true)) continue;
    $fileList[] = $f->getPathname();
    $src0 = @file_get_contents($f->getPathname());
    if ($src0 !== false && preg_match_all('/^\s*function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(/m', $src0, $mm)) {
        foreach ($mm[1] as $fn0) $funcNames[strtolower($fn0)] = $fn0;
    }
}
$nfiles = 0; $nclasses = 0; $nfuncs = 0;
$GLOBALS['PGD_FUNCS'] = $funcNames;
foreach ($files as $f) {
    if (!in_array($f->getExtension(), ['php', 'inc'], true)) continue;
    $path = $f->getPathname();
    $src = @file_get_contents($path);
    if ($src === false || strlen($src) > 800000) continue;
    $nfiles++;
    try { $recs = parse_file($src, $path); } catch (Throwable $e) { continue; }
    foreach (parse_functions($src, $path) as $fr) { fwrite($out, json_encode($fr, JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE) . "\n"); $nfuncs++; }
    foreach ($recs as $r) {
        $j = json_encode($r, JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
        if (is_string($j)) { fwrite($out, $j . "\n"); $nclasses++; }
    }
}
fprintf(STDERR, "files=%d classes=%d funcs=%d\n", $nfiles, $nclasses, $nfuncs);
fclose($out);

function parse_functions(string $src, string $path): array {
    $out = [];
    if (!preg_match_all('/^\s*function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(/m', $src, $mm, PREG_OFFSET_CAPTURE)) return $out;
    $T = toks($src);
    foreach ($mm[1] as $i => $cap) {
        $name = $cap[0];
        // locate the function token and parse its body like a method
        for ($k = 0; $k < count($T); $k++) {
            if ($T[$k][0] === T_FUNCTION) {
                $kk = $k + 1;
                while ($kk < count($T) && $T[$kk][0] !== T_STRING && $T[$kk][1] !== '(' && $T[$kk][1] !== ';') $kk++;
                if ($kk < count($T) && $T[$kk][1] === $name && $kk + 1 < count($T) && $T[$kk + 1][1] === '(') {
                    $b = $kk + 1; $d = 0;
                    while ($b < count($T)) { if ($T[$b][1] === '(') $d++; elseif ($T[$b][1] === ')') { $d--; if ($d === 0) break; } $b++; }
                    while ($b < count($T) && $T[$b][1] !== '{') { if ($T[$b][1] === ';') break; $b++; }
                    if ($b < count($T) && $T[$b][1] === '{') {
                        $dd = 1; $e = $b + 1;
                        while ($e < count($T) && $dd > 0) { if ($T[$e][1] === '{') $dd++; elseif ($T[$e][1] === '}') $dd--; $e++; }
                        $m = parse_method($T, $k, $e, $name);
                        $out[] = ['file' => $path, 'fqcn' => '#fn:' . $name, 'short' => '#fn:' . $name,
                                  'extends' => null, 'interfaces' => [], 'abstract' => false, 'final' => false,
                                  'typed_props' => [], 'props' => [], 'methods' => [$m]];
                    }
                    break;
                }
            }
        }
    }
    return $out;
}

function toks(string $src): array {
    $t = [];
    $drop = [T_WHITESPACE, T_COMMENT, T_DOC_COMMENT];
    if (class_exists('PhpToken')) {
        foreach (PhpToken::tokenize($src) as $pt) {
            if (in_array($pt->id, $drop, true)) continue;
            $t[] = [$pt->id, $pt->text, $pt->line];
        }
    } else {
        foreach (token_get_all($src) as $tt) {
            if (is_array($tt) && in_array($tt[0], $drop, true)) continue;
            $t[] = [is_array($tt) ? $tt[0] : 0, is_array($tt) ? $tt[1] : $tt, is_array($tt) ? $tt[2] : 0];
        }
    }
    return $t;
}

function parse_file(string $src, string $path): array {
    $T = toks($src);
    $n = count($T);
    $ns = '';
    $recs = [];
    for ($i = 0; $i < $n; $i++) {
        if ($T[$i][0] === T_NAMESPACE) {
            $j = $i + 1; $name = '';
            while ($j < $n && $T[$j][0] !== T_STRING && $T[$j][0] !== T_NAME_QUALIFIED
                   && $T[$j][0] !== T_NAME_FULLY_QUALIFIED && $T[$j][1] !== '{' && $T[$j][1] !== ';') $j++;
            if ($j < $n && ($T[$j][0] === T_NAME_QUALIFIED || $T[$j][0] === T_NAME_FULLY_QUALIFIED)) {
                $name = ltrim($T[$j][1], '\\');
            } else {
                while ($j < $n && $T[$j][0] === T_STRING) {
                    $name .= $T[$j][1]; $j++;
                    if ($j < $n && $T[$j][1] === '\\') { $name .= '\\'; $j++; }
                }
            }
            $ns = $name;
        }
        if (!in_array($T[$i][0], [T_CLASS, T_TRAIT, T_INTERFACE], true)) continue;
        $k = $i + 1;
        if (!($k < $n && $T[$k][0] === T_STRING)) continue; // anonymous/abstract keyword forms handled below
        $short = $T[$k][1];
        $j = $k + 1;
        $extends = null; $ifaces = [];
        $abstract = false; $final = false;
        for ($b = $i - 1; $b >= 0 && $b >= $i - 4; $b--) {
            if ($T[$b][0] === T_ABSTRACT) $abstract = true;
            if ($T[$b][0] === T_FINAL) $final = true;
        }
        while ($j < $n && $T[$j][1] !== '{' && $T[$j][1] !== ';') {
            if ($T[$j][0] === T_EXTENDS) {
                $j++; $nm = '';
                while ($j < $n && ($T[$j][0] === T_STRING || $T[$j][0] === T_NS_SEPARATOR)) { $nm .= $T[$j][1]; $j++; }
                $extends = $nm; $j--;
            } elseif ($T[$j][0] === T_IMPLEMENTS) {
                $j++;
                while ($j < $n && $T[$j][1] !== '{') {
                    if ($T[$j][0] === T_STRING || $T[$j][0] === T_NAME_QUALIFIED || $T[$j][0] === T_NAME_FULLY_QUALIFIED) {
                        $nm = ltrim($T[$j][1], '\\'); $j++;
                        while ($j < $n && ($T[$j][0] === T_NS_SEPARATOR || $T[$j][0] === T_STRING)) { $nm .= $T[$j][1]; $j++; }
                        $ifaces[] = $nm; $j--;
                    }
                    $j++;
                }
                break;
            }
            $j++;
        }
        if ($j >= $n || $T[$j][1] !== '{') continue;
        $fqcn = ($ns !== '' ? $ns . '\\' : '') . $short;
        $rec = ['file' => $path, 'fqcn' => $fqcn, 'short' => $short,
                'extends' => $extends, 'interfaces' => $ifaces, 'abstract' => $abstract, 'final' => $final,
                'typed_props' => [], 'props' => [], 'methods' => []];
        $depth = 1; $j++;
        parse_body($T, $j, $rec, $n);
        $recs[] = $rec;
        $i = $j;
    }
    return $recs;
}

function parse_body(array $T, int &$i, array &$rec, int $n): void {
    $vis = [T_PUBLIC, T_PROTECTED, T_PRIVATE, T_VAR];
    $typeTok = [T_STRING, T_NS_SEPARATOR, T_ARRAY, T_CALLABLE];
    while ($i < $n) {
        $id = $T[$i][0]; $txt = $T[$i][1];
        if ($txt === '}') { $i++; return; }
        if ($txt === '{') {
            $d = 1; $i++;
            while ($i < $n && $d > 0) { if ($T[$i][1] === '{') $d++; elseif ($T[$i][1] === '}') $d--; $i++; }
            continue;
        }
        if (in_array($id, $vis, true) || $id === T_STATIC) {
            $j = $i;
            while ($j < $n && (in_array($T[$j][0], $vis, true) || $T[$j][0] === T_STATIC || $T[$j][0] === T_READONLY)) $j++;
            $type = '';
            while ($j < $n && $T[$j][0] !== T_VARIABLE && $T[$j][0] !== T_FUNCTION &&
                   (in_array($T[$j][0], $typeTok, true) || $T[$j][1] === '|' || $T[$j][1] === '?' || $T[$j][0] === T_STATIC)) {
                $type .= $T[$j][1]; $j++;
            }
            if ($j < $n && $T[$j][0] === T_VARIABLE && $type !== '') {
                $pname = ltrim($T[$j][1], '$');
                $k = $j;
                while ($k < $n && $T[$k][1] !== ';') {
                    if ($T[$k][1] === '{') { $d = 1; $k++; while ($k < $n && $d > 0) { if ($T[$k][1] === '{') $d++; elseif ($T[$k][1] === '}') $d--; $k++; } continue; }
                    $k++;
                }
                $rec['typed_props'][$pname] = $type;
                $i = $k; continue;
            }
            $i = $j; continue;
        }
        if ($id === T_FUNCTION) {
            $k = $i + 1;
            while ($k < $n && $T[$k][0] !== T_STRING && $T[$k][1] !== '(' && $T[$k][1] !== ';') $k++;
            if ($k < $n && $T[$k][0] === T_STRING && $k + 1 < $n && $T[$k + 1][1] === '(') {
                $mname = $T[$k][1];
                $b = $k + 1; $pd = 0;
                while ($b < $n) { if ($T[$b][1] === '(') $pd++; elseif ($T[$b][1] === ')') { $pd--; if ($pd === 0) break; } $b++; }
                while ($b < $n && $T[$b][1] !== '{') { if ($T[$b][1] === ';') break; $b++; }
                if ($b < $n && $T[$b][1] === '{') {
                    $d = 1; $e = $b + 1;
                    while ($e < $n && $d > 0) { if ($T[$e][1] === '{') $d++; elseif ($T[$e][1] === '}') $d--; $e++; }
                    $m = parse_method($T, $i, $e, $mname);
                    $rec['methods'][] = $m;
                    $i = $e; continue;
                }
            }
        }
        $i++;
    }
}

function src_slice(array $T, int $from, int $to): string {
    $s = '';
    for ($x = $from; $x < $to; $x++) {
        $s .= $T[$x][1];
        if (strlen($s) > 2400) break;
    }
    return $s;
}

function parse_method(array $T, int $fnTok, int $end, string $mname): array {
    $s = $fnTok;
    $m = ['name' => $mname,
          'magic' => (strncmp($mname, '__', 2) === 0),
          'static' => false,
          'calls' => [], 'static_calls' => [], 'new' => [], 'func_calls' => [],
          'prop_reads' => [], 'prop_writes' => [],
          'stringifies' => [], 'cb_snippets' => [], 'strings' => [],
          'returns_prop' => null, 'guards' => [], 'events' => [], 'strargs' => [], 'invokes' => [], 'invokes_local' => [], 'iterates' => [], 'newvar' => false, 'arrayreads' => [], 'arrayreads_local' => [], 'autocalls' => false,
          'src' => src_slice($T, $s, $end)];
    for ($q = $s - 1; $q >= max(0, $s - 4); $q--) { if ($T[$q][0] === T_STATIC) { $m['static'] = true; break; } }
    for ($i = $s; $i < $end; $i++) {
        $id = $T[$i][0]; $txt = $T[$i][1];

        // ---- method calls on variables / properties (incl. result chains) ----
        if ($id === T_VARIABLE && $i + 3 < $end && $T[$i + 1][1] === '->') {
            $recvVar = ltrim($txt, '$');
            $chain = []; $j = $i + 2;
            while ($j + 1 < $end && $T[$j][0] === T_STRING && $T[$j + 1][1] === '->') { $chain[] = $T[$j][1]; $j += 2; }
            if ($j < $end && $T[$j][0] === T_STRING && $j + 1 < $end && $T[$j + 1][1] === '(') {
                $method = $T[$j][1];
                if ($recvVar === 'this') {
                    if ($chain) { $m['calls'][] = ['recv' => 'prop:' . implode('.', $chain), 'method' => $method]; $m['prop_reads'][] = $chain[0]; }
                    else $m['calls'][] = ['recv' => 'this', 'method' => $method];
                } else {
                    $m['calls'][] = ['recv' => $chain ? 'varprop:' . $recvVar . ':' . implode('.', $chain) : 'var:' . $recvVar, 'method' => $method];
                }
                $a = $j + 1; $d = 0;
                while ($a < $end) { if ($T[$a][1] === '(') $d++; elseif ($T[$a][1] === ')') { $d--; if ($d === 0) break; } $a++; }
                // magic-entry constructor coercion: __wakeup/__unserialize calling
                // $this->__construct($this->prop) — parent constructor (DateTime etc.) coerces
                if ($method === '__construct' && in_array($mname, ['__wakeup', '__unserialize'], true)) {
                    for ($q = $j + 2; $q < $a && $q < $end; $q++) {
                        if ($T[$q][1] === '$this' && $q + 2 < $end && $T[$q + 1][1] === '->'
                            && $T[$q + 2][0] === T_STRING) {
                            $m['strargs'][] = 'this:' . $T[$q + 2][1];
                        }
                    }
                }
                while ($a + 2 < $end && $T[$a][1] === ')' && $T[$a + 1][1] === '->') {
                    // walk ->A->B->C until the segment followed by '(' — that is the call
                    $hop = $a + 1; $pathhops = [];
                    while ($hop + 1 < $end && $T[$hop][1] === '->' && $T[$hop + 1][0] === T_STRING) {
                        $pathhops[] = $T[$hop + 1][1];
                        if ($hop + 2 < $end && $T[$hop + 2][1] === '(') {
                            $m['calls'][] = ['recv' => 'ret:' . $method . '.' . implode('.', array_slice($pathhops, 0, -1)), 'method' => end($pathhops)];
                            $a2 = $hop + 2; $d2 = 0;
                            while ($a2 < $end) { if ($T[$a2][1] === '(') $d2++; elseif ($T[$a2][1] === ')') { $d2--; if ($d2 === 0) break; } $a2++; }
                            $hop = $a2 - 1;
                            $pathhops = [];
                            if ($hop + 2 < $end && $T[$hop + 1][1] === ')' && $T[$hop + 2][1] === '->') { $hop = $hop + 1; continue; }
                            break;
                        }
                        $hop += 2;
                    }
                    $a = $hop;
                }
                $i = $j; continue;
            }
            // callable property invocation: $this->cb(   (single arrow, no method name)
            if ($recvVar === 'this' && $T[$i + 2][0] === T_STRING && $i + 3 < $end && $T[$i + 3][1] === '(' && !$chain) {
                $m['invokes'][] = $T[$i + 2][1];
                $i += 3; continue;
            }
            // array access on a property: $this->coll[$k]  ->  offsetGet dispatch
            if ($recvVar === 'this' && $T[$i + 2][0] === T_STRING && $i + 3 < $end && $T[$i + 3][1] === '[') {
                $m['arrayreads'][] = 'this:' . $T[$i + 2][1];
            }
            // plain property read/write $this->p
            if ($recvVar === 'this' && $T[$i + 2][0] === T_STRING) {
                $pp = $T[$i + 2][1];
                $k = $i + 3;
                while ($k < $end && $T[$k][1] === '[') { $d = 1; $k++; while ($k < $end && $d > 0) { if ($T[$k][1] === '[') $d++; elseif ($T[$k][1] === ']') $d--; $k++; } }
                if ($k < $end && $T[$k][1] === '=' && ($k + 1 >= $end || $T[$k + 1][1] !== '=')) $m['prop_writes'][] = $pp;
                else $m['prop_reads'][] = $pp;
            }
            continue;
        }

        // local-variable array read: $x['k']  — iterated/assigned values may be attacker objects
        if ($id === T_VARIABLE && $txt !== '$this' && $i + 1 < $end && $T[$i + 1][1] === '['
            && ($i === $s || ($T[$i - 1][1] !== '->' && $T[$i - 1][1] !== '::'))) {
            $m['arrayreads_local'][] = ltrim($txt, '$');
        }

        // local-variable callable invocation: $x(  (value typically flows from a property)
        if ($id === T_VARIABLE && $txt !== '$this' && $i + 1 < $end && $T[$i + 1][1] === '('
            && ($i === $s || ($T[$i - 1][1] !== '->' && $T[$i - 1][1] !== '::' && $T[$i - 1][1] !== '?->'))) {
            $m['invokes_local'][] = ltrim($txt, '$');
        }

        // ---- static call A\B::m( ----
        if ($id === T_STRING && $i + 1 < $end && $T[$i + 1][1] === '::' && $i + 3 < $end && $T[$i + 2][0] === T_STRING && $T[$i + 3][1] === '(') {
            $cls = $txt; $q = $i - 1;
            if ($q >= $s && ($T[$q][0] === T_NAME_QUALIFIED || $T[$q][0] === T_NAME_FULLY_QUALIFIED)) {
                $cls = ltrim($T[$q][1], '\\');
            } else {
                while ($q >= $s && ($T[$q][0] === T_NS_SEPARATOR || $T[$q][0] === T_STRING)) { $cls = $T[$q][1] . $cls; $q--; }
            }
            if (in_array($cls, ['parent', 'self', 'static'], true)) $m['calls'][] = ['recv' => 'this', 'method' => $T[$i + 2][1]];
            else $m['static_calls'][] = ['class' => ltrim($cls, '\\'), 'method' => $T[$i + 2][1]];
            $i += 2; continue;
        }

        // ---- new X( ----
        if ($id === T_NEW && $i + 1 < $end && $T[$i + 1][0] === T_VARIABLE) {
            $m['newvar'] = true;
        }
        if ($id === T_NEW && $i + 1 < $end && $T[$i + 1][0] !== T_VARIABLE) {
            $j = $i + 1; $cls = '';
            if ($j < $end && ($T[$j][0] === T_NAME_QUALIFIED || $T[$j][0] === T_NAME_FULLY_QUALIFIED)) {
                $cls = ltrim($T[$j][1], '\\'); $j++;
            } else {
                while ($j < $end && ($T[$j][0] === T_STRING || $T[$j][0] === T_NS_SEPARATOR)) { $cls .= $T[$j][1]; $j++; }
            }
            if ($cls !== '') $m['new'][] = ltrim($cls, '\\');
            continue;
        }

        // constructor argument coercion from magic entry: __wakeup/__unserialize calls
        // $this->__construct($this->prop) — the constructor chain coerces (DateTime etc.)
        if (in_array($mname, ['__wakeup', '__unserialize'], true)
            && $id === T_VARIABLE && $txt === '$this' && $i + 2 < $end
            && $T[$i + 1][1] === '->' && $T[$i + 2][0] === T_STRING
            && $T[$i + 2][1] === '__construct' && $i + 3 < $end && $T[$i + 3][1] === '(') {
            // scan constructor arguments for $this->prop or $this->prop[k]
            $q = $i + 4;
            $d = 1;
            while ($q < $end && $d > 0) {
                if ($T[$q][1] === '(') $d++;
                elseif ($T[$q][1] === ')') { $d--; if ($d === 0) break; }
                if ($T[$q][1] === '$this' && $q + 2 < $end && $T[$q + 1][1] === '->'
                    && $T[$q + 2][0] === T_STRING) {
                    $m['strargs'][] = 'this:' . $T[$q + 2][1];
                }
                $q++;
            }
        }

        // string concatenation coercion:  $x . $this->prop  /  $this->prop . $x
        if ($txt === '.' && $i > $s && $i + 1 < $end) {
            for ($side = $i - 1; $side >= max($s, $i - 4); $side--) {
                if ($T[$side][1] === '$this' && $side + 2 < $end && $T[$side + 1][1] === '->'
                    && $side + 2 === $i - 0 || ($T[$side][1] === '$this' && $side + 3 === $i && $T[$side + 1][1] === '->')) {
                    if ($T[$side + 2][0] === T_STRING) $m['strargs'][] = 'this:' . $T[$side + 2][1];
                }
            }
            if ($T[$i - 1][0] === T_STRING && $i >= $s + 2 && $T[$i - 2][1] === '->' && $T[$i - 3][1] === '$this') {
                $m['strargs'][] = 'this:' . $T[$i - 1][1];
            }
            if ($i + 3 < $end && $T[$i + 1][1] === '$this' && $T[$i + 2][1] === '->' && $T[$i + 3][0] === T_STRING) {
                $m['strargs'][] = 'this:' . $T[$i + 3][1];
            }
        }

        // foreach object iteration -> Iterator-method dispatch (current/valid/key/next/rewind)
        if ($id === T_FOREACH && $i + 5 < $end && $T[$i + 1][1] === '(') {
            if ($T[$i + 2][1] === '$this' && $T[$i + 3][1] === '->') {
                if ($T[$i + 4][0] === T_STRING) $m['iterates'][] = 'this:' . $T[$i + 4][1];
            } elseif ($T[$i + 2][0] === T_VARIABLE && $T[$i + 2][1] !== '$this') {
                $m['iterates'][] = 'var:' . ltrim($T[$i + 2][1], '$');
            }
        }

        // ---- plain function call / include (with result chain + arg scans) ----
        // PHP8: \glob_func() is ONE token (T_NAME_FULLY_QUALIFIED), not T_NS_SEPARATOR+T_STRING
        if (($id === T_NAME_FULLY_QUALIFIED || $id === T_NAME_QUALIFIED) && $i + 1 < $end && $T[$i + 1][1] === '(') {
            $txt = ltrim($txt, '\\');
            $id = T_STRING;
        }
        $isFnCall = ($id === T_STRING && $i + 1 < $end && $T[$i + 1][1] === '(');
        $incTok = in_array($id, [T_INCLUDE, T_INCLUDE_ONCE, T_REQUIRE, T_REQUIRE_ONCE], true);
        if ($isFnCall || $incTok) {
            $fn = $incTok ? strtolower($txt) : $txt;
            if ($incTok || in_array($fn, FUNC_SINKS, true)) $m['func_calls'][] = $fn;
            if (isset($GLOBALS['PGD_FUNCS'][strtolower($txt)]) && !in_array($txt, FUNC_SINKS, true)) {
                $m['calls'][] = ['recv' => 'func', 'method' => $txt];
            }
            $j = $i + 1; $d = 0;
            if ($j < $end && $T[$j][1] === '(') {
                while ($j < $end) { if ($T[$j][1] === '(') $d++; elseif ($T[$j][1] === ')') { $d--; if ($d === 0) break; } $j++; }
            }
            // string-function argument coercion sites
            if (!$incTok && (in_array($fn, STRING_FUNCS, true) || in_array($fn, FUNC_SINKS, true) || in_array($fn, COERCE_FUNCS, true))) {
                for ($q = $i + 2; $q < $j && $q < $end; $q++) {
                    if ($T[$q][1] === '$this' && $q + 2 < $end && $T[$q + 1][1] === '->' && $T[$q + 2][0] === T_STRING) {
                        $m['strargs'][] = 'this:' . $T[$q + 2][1];
                    } elseif ($T[$q][0] === T_VARIABLE && $T[$q][1] !== '$this') {
                        $m['strargs'][] = 'var:' . ltrim($T[$q][1], '$');
                    }
                }
            }
            // call_user_func family: snippet + property mining
            if (in_array($fn, ['class_exists', 'interface_exists', 'enum_exists', 'spl_autoload_call', 'method_exists'], true)) {
                $m['autocalls'] = true;
            }
            if (in_array($fn, ['call_user_func', 'call_user_func_array'], true)) {
                $snip = ''; for ($q = $i; $q < min($j + 1, $i + 60); $q++) $snip .= $T[$q][1];
                $m['cb_snippets'][] = substr($snip, 0, 400);
                if (preg_match('/\$this->(\w+)/', $snip, $mm)) $m['invokes'][] = $mm[1];
            }
            // chained result call )->foo(
            while ($j + 3 < $end && $T[$j][1] === ')' && $T[$j + 1][1] === '->' && $T[$j + 2][0] === T_STRING && $T[$j + 3][1] === '(') {
                $m['calls'][] = ['recv' => 'ret:' . $fn, 'method' => $T[$j + 2][1]];
                $j2 = $j + 3; $d2 = 0;
                while ($j2 < $end) { if ($T[$j2][1] === '(') $d2++; elseif ($T[$j2][1] === ')') { $d2--; if ($d2 === 0) break; } $j2++; }
                $j = $j2;
            }
            continue;
        }

        // ---- misc facts ----
        if ($id === T_ECHO || $id === T_PRINT) $m['stringifies'][] = $id === T_ECHO ? 'echo' : 'print';
        // (string)$var  → string-coercion site on that variable
        if ($id === T_STRING_CAST && $i + 3 < $end && $T[$i + 1][1] === '(') {
            if ($T[$i + 2][1] === '$this' && $i + 4 < $end && $T[$i + 3][1] === '->') {
                if ($T[$i + 4][0] === T_STRING) $m['strargs'][] = 'this:' . $T[$i + 4][1];
            } elseif ($T[$i + 2][0] === T_VARIABLE && $T[$i + 2][1] !== '$this') {
                $m['strargs'][] = 'var:' . ltrim($T[$i + 2][1], '$');
            }
        }
        if ($id === T_CONSTANT_ENCAPSED_STRING) {
            $v = trim($txt, "'\"");
            if (strlen($v) >= 2 && strlen($v) <= 64 && count($m['strings']) < 40) $m['strings'][] = $v;
        }
        if (in_array($id, [T_IF, T_WHILE, T_ELSEIF], true) && $i + 1 < $end && $T[$i + 1][1] === '(') {
            $d = 0; $j = $i + 1;
            while ($j < $end) { if ($T[$j][1] === '(') $d++; elseif ($T[$j][1] === ')') { $d--; if ($d === 0) break; } $j++; }
            for ($q = $i; $q < $j && $q < $end; $q++) {
                if ($T[$q][1] === '$this' && $q + 2 < $end && $T[$q + 1][1] === '->' && $T[$q + 2][0] === T_STRING) {
                    $m['guards'][] = $T[$q + 2][1];
                }
            }
        }
        if ($id === T_STRING && $i + 1 < $end && $T[$i + 1][1] === '('
            && preg_match('/^(attach|attachListener|addListener|on|once|trigger|triggerEvent|emit|fire|fireEvent)/i', $txt)
            && $i + 3 < $end && $T[$i + 2][0] === T_CONSTANT_ENCAPSED_STRING) {
            $kind = preg_match('/^(attach|on|add)/i', $txt) ? 'attach' : 'trigger';
            $m['events'][] = $kind . ':' . trim($T[$i + 2][1], "'\"");
        }
        if ($id === T_RETURN && $i + 4 < $end && $T[$i + 1][1] === '$this' && $T[$i + 2][1] === '->'
            && $T[$i + 3][0] === T_STRING && $T[$i + 4][1] === ';') {
            $m['returns_prop'] = $T[$i + 3][1];
        }
    }
    $m['prop_reads'] = array_values(array_unique($m['prop_reads']));
    $m['prop_writes'] = array_values(array_unique($m['prop_writes']));
    $m['new'] = array_values(array_unique($m['new']));
    $m['func_calls'] = array_values(array_unique($m['func_calls']));
    $m['guards'] = array_values(array_unique($m['guards']));
    $m['events'] = array_values(array_unique($m['events']));
    $m['strargs'] = array_values(array_unique($m['strargs']));
    $m['invokes'] = array_values(array_unique($m['invokes']));
    $m['invokes_local'] = array_values(array_unique($m['invokes_local']));
    $m['iterates'] = array_values(array_unique($m['iterates']));
    $m['arrayreads'] = array_values(array_unique($m['arrayreads'] ?? []));
    $m['arrayreads_local'] = array_values(array_unique($m['arrayreads_local'] ?? []));
    return $m;

}
