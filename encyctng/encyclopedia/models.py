from datetime import timedelta
import json
from pathlib import Path
import random
from urllib.parse import urlparse, urlunparse

from bs4 import BeautifulSoup
from django import forms
from django.conf import settings
from django.core.cache import cache
from django.db import connection, models
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from modelcluster.contrib.taggit import ClusterTaggableManager
from modelcluster.fields import ParentalKey, ParentalManyToManyField
from taggit.models import TaggedItemBase
from wagtail.admin.forms import WagtailAdminPageForm
from wagtail.admin.panels import (
    FieldPanel, FieldRowPanel, InlinePanel, MultiFieldPanel)
from wagtail.admin.panels import TabbedInterface, ObjectList
from wagtail.blocks import CharBlock, RichTextBlock
from wagtail.fields import RichTextField, StreamField
from wagtail import hooks
from wagtail.images.models import Image
from wagtail.models.media import Collection
from wagtail.models import Page, Orderable
from wagtail.models.sites import Site
from wagtail.search import index
from wagtail.snippets.models import register_snippet

from editors.models import Author
from encyclopedia.blocks import (
    ArticleTextBlock, EncycStreamBlock, HeadingBlock, QuoteBlock, TableBlock,
    ImageBlock, VideoBlock, DocumentBlock,
    DDRObjectBlock,
)
from encyclopedia.blocks import (
    MEDIA_BLOCK_TYPES, CAROUSEL_BLOCK_TYPES, MEDIA_THUMBNAIL_BLOCK_TYPES
)
from encyclopedia.citations import Citation
from encyclopedia import databoxes
from encyclopedia import ddr
from encyclopedia import footnotes
from encyclopedia import util


SITE_DOMAINS = [
    s.hostname for s in Site.objects.all() if s.hostname != 'localhost'
]


def load_mediawiki_titles():
    """Map MediaWiki titles to original title text and to Wagtail slug titles
    """
    key = 'mediawiki-titles'
    results = cache.get(key)
    if not results:
        try:
            mw = wiki.MediaWiki()
            allpages = mw.mw.allpages()
        except:
            allpages = []
        results = {
            page.normalize_title(page.page_title): {
                'title': page.page_title,
                'slug': slugify(page.page_title)
            }
            for page in [page for page in allpages]
        }
        cache.set(key, results, settings.CACHE_TIMEOUT)
    return results


class ArticlesIndexPage(Page):
    intro = RichTextField(blank=True)

    content_panels = Page.content_panels + [
        FieldPanel('intro'),
    ]

    def get_context(self, request):
        """Override context: only published posts in reverse-chrono order
        """
        context = super().get_context(request)
        articles = self.get_children().live().order_by('-first_published_at')
        context['articles'] = articles
        return context


class ArticleForm(WagtailAdminPageForm):
    """Validate fields on Article edit form"""

    def clean(self):
        cleaned_data = super().clean()

        # Prevent users from clobbering other Articles' titles
        # Technically we check the *slug* for uniqueness
        article = super().__dict__['instance']
        slug = slugify(cleaned_data['title'])
        used = None
        if article.id:  # existing article
            try:
                used = Article.objects.filter(slug=slug).exclude(id=article.id)
            except Article.DoesNotExist:
                pass
        else:  # new article
            try:
                used = Article.objects.filter(slug=slug)
            except Article.DoesNotExist:
                pass
        if used:
            self.add_error('title', 'Title is used by another article.')

        return cleaned_data


class ArticleTopic(models.Model):
    """Article topics/categories
    Replaces taggit tags which were deemed too freeform
    """
    id = models.CharField(max_length=255, primary_key=True)
    name = models.CharField(max_length=255)

    def __str__(self):
        return self.id

    def __repr__(self):
        return f"<ArticleTopic {self.id}>"

    @staticmethod
    def topics(include_images=False):
        """Return dict of ArticleTopics w article counts and (optionally) images

        Image objects are needed for the home page topics list template
        but they cannot be cached because they cannot be serialized to JSON,
        so we'll only add them if requested. (Maybe I'm overthinking this?)
        """
        key = 'article-topics'
        results = cache.get(key)
        if not results:
            topics = ArticleTopic.objects.annotate(models.Count('article')) \
                                         .order_by('id')
            results = [
                {
                    'id': topic.id,
                    'title': topic.name,
                    'url': reverse('encyc-articles-topic',args=[topic.id]),
                    'articles': topic.article__count,
                }
                for topic in topics
            ]
            cache.set(key, results, settings.CACHE_TIMEOUT)
        if include_images:
            images = {
                slugify(image.title): image
                for image in Image.objects.filter(
                        collection=Collection.objects.get(name='Topics')
                )
            }
            for topic in results:
                try:
                    topic['image'] = images.pop(topic['id'])
                except KeyError:
                    pass
        return results


class ArticleTag(TaggedItemBase):
    content_object = ParentalKey(
        'Article',
        related_name='tagged_items',
        on_delete=models.CASCADE
    )


class ArticleTagPage(Page):
    def get_context(self, request):
        # filter by tag
        tag = request.GET.get('tag')
        articles = Article.objects.filter(tags__name=tag)
        # update template content
        context = super().get_context(request)
        context['articles'] = articles
        return context


class Article(Page):
    title_sort = models.CharField(
        max_length=255, blank=True, null=True,
        help_text='Stripped-down title used for ordering articles in lists. Stop words removed, etc.',
    )
    description = StreamField([
            ('paragraph', ArticleTextBlock()),
        ],
        blank=False,
        use_json_field=True,
        help_text='Single paragraph that will be shown in lists, search results, etc.',
    )
    signature_image = models.ForeignKey(
        'wagtailimages.Image',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+'
    )
    signature_url = models.URLField(
        null=True,
        blank=True,
    )
    body = StreamField([
            ('heading', HeadingBlock()),
            ('paragraph', ArticleTextBlock()),
            ('embed', EncycStreamBlock()),
            ('quote', QuoteBlock()),
            ('table', TableBlock()),
            ('imageblock', ImageBlock()),
            ('videoblock', VideoBlock()),
            ('documentblock', DocumentBlock()),
            ('ddrobjectblock', DDRObjectBlock()),
        ],
        blank=True,
        use_json_field=True,
        help_text='The main body of the article.',
    )
    footnotes = RichTextField(blank=True, null=True, editable=False)
    authors = ParentalManyToManyField('editors.Author', blank=True)
    related_articles = StreamField(
        [('paragraph', ArticleTextBlock())],
        blank=True, null=True, use_json_field=True,
        help_text='List of related articles in the Encyclopedia.',
    )
    related_json = models.TextField(blank=True, null=True, editable=False)
    topics = ParentalManyToManyField('ArticleTopic', blank=True)
    tags = ClusterTaggableManager(through=ArticleTag, blank=True)
    mw_page_id = models.IntegerField(blank=True, null=True)
    mw_url = models.CharField(max_length=255, blank=True, null=True)
    mw_lastmod_ts = models.DateTimeField(blank=True, null=True)
    mw_lastmod_revid = models.IntegerField(blank=True, null=True)
    mw_first_published_ts = models.DateTimeField(blank=True, null=True)
    mw_first_published_revid = models.IntegerField(blank=True, null=True)
    mw_migration_ts = models.DateTimeField(blank=True, null=True)

    search_fields = Page.search_fields + [
        index.SearchField('description'),
        index.SearchField('body'),
        index.SearchField('footnotes'),
    ]
    content_panels = Page.content_panels + [
        FieldPanel('description'),
        FieldPanel('body'),
        #FieldPanel('footnotes'),
    ]
    promote_panels = [
        MultiFieldPanel([
            FieldPanel('title_sort'),
            FieldPanel('authors', widget=forms.SelectMultiple),
            FieldPanel('related_articles'),
            FieldPanel('topics'),
            FieldPanel('tags'),
        ], heading='Metadata'),
    ]
    settings_panels = []
    base_form_class = ArticleForm

    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    subpage_types = []
    template = 'patterns/pages/article/article.html'

    class Meta:
        ordering = ['title_sort','title']
        verbose_name = "Basic Article (no databox)"
        verbose_name_plural = "Basic Articles (no databox)"

    def save(self, *args, **kwargs):
        if not self.title_sort:
            self.title_sort = slugify(self.title)
        self.slug = slugify(self.slug)  # force slug/url to be all-ASCII
        # get DDRobjectBlock data before choosing signature
        DDRObjectBlock.update_ddrobject_embeds(self)
        self.set_signature()
        super(Article, self).save(*args, **kwargs)

    def initial(self):
        return self.title[0].upper()

    def citation(self):
        try:
            last_published_at = self.last_published_at.strftime('%c %Z')
        except:
            last_published_at = None
        c = Citation(self)
        return {
            'title': self.title,
            'meta': [
                {'label': 'Page name', 'value': self.title},
                {'label': 'Author(s)', 'value': 'Densho Encyclopedia contributors'},
                {'label': 'Publisher', 'value': 'Densho Encyclopedia'},
                {'label': 'Date of last revision', 'value': last_published_at},
                {'label': 'Date retrieved',
                 'value': timezone.now().strftime('%c %Z')},
                {'label': 'Permanent URL',
                 'value': f"{self.url}"},
            ],
            'apa':     c.apa,
            'bibtex':  c.bibtex,
            'chicago': c.chicago,
            'cse':     c.cse,
            'mhra':    c.mhra,
            'mla':     c.mla,
    }

    def comingsoon(self):
        return 'comingsoon' in [t.name for t in self.tags.all()]

    def hero(self):
        return {
            'title': self.title,
            'type': 'article',
            'introduction': self.description,
            'meta': [],
        }

    def table_of_contents(self, request):
        """Makes Table-of-Contents dict from article.body blocks

        Also modifies heading blocks to add numbering.
        """
        return table_of_contents(self, request)

    def list_footnotes(self):
        return []

    def authors_all(self):
        return [a for a in self.authors.all()]

    def media_blocks(self):
        """Generator that returns only Article's media blocks
        """
        for block in self.body:
            if block.block_type in MEDIA_BLOCK_TYPES:
                yield block

    def set_signature(self):
        """Get signature and assign to signature_image/_url

        Article signature can be one of
        - Image.image (Wagtail Image object)
        - Video/Document.display (Wagtail Image object)
        - DDRObject.meta.image_url (str)
        and will be assigned to .signature_image or .signature_url
        Default is both are blank.
        """
        signature = self.choose_signature()
        # it's one or the other
        if isinstance(signature, str):
            self.signature_image = None
            self.signature_url = signature
        else:
            self.signature_image = signature
            self.signature_url = None

    def choose_signature(self):
        """Scans media blocks and chooses the Article.signature_image/_url

        Article.signature_image is the image that is shown in lists.
        Article.signature_url is an offsite image ie DDRObject

        This function
        - Iterates through article.body blocks
        - Gets the first Image/Video/DocumentBlock where signature is checked.
        - If Block has an 'image' or 'display', set article.signature_image and break.
        - If no blocks are selected
        - iterate through article.body blocks
        - select the first Block with an 'image' or 'display' and set.
        There might be multiple media Blocks with checkboxes but that's the
        author's problem.
        """
        # Get the first ImageBlock where signature is checked
        # If it has an image, that's the signature image
        for block in self.media_blocks():
            if block.block_type in MEDIA_BLOCK_TYPES:
                if block.value.get('signature', None):
                    if block.block_type == 'imageblock':  # image
                        return block.value['image']
                    elif block.block_type in MEDIA_THUMBNAIL_BLOCK_TYPES:
                        return block.value['display']
                    elif block.block_type == 'ddrobjectblock':
                        meta = block.value.get('metadata', {})
                        if isinstance(meta, str):
                            meta = json.loads(meta)
                        return meta.get('image_url')
        # Didn't find one, so just get the first image
        for block in self.media_blocks():
            if block.block_type in MEDIA_BLOCK_TYPES:
                if block.block_type == 'imageblock':  # image
                    return block.value['image']
                elif block.block_type in MEDIA_THUMBNAIL_BLOCK_TYPES:
                    return block.value['display']
                elif block.block_type == 'ddrobjectblock':
                    meta = block.value.get('metadata', {})
                    if isinstance(meta, str):
                        meta = json.loads(meta)
                    return meta.get('image_url')
        # We want to know if images are missing from media blocks
        # If signature is still blank at this point just return None

    def body_with_carousels(self):
        """Returns Article.body blocks with adjacent media blocks in carousels

        The logic is like this:
        - Iterate through the blocks in Article.body, making a new list.
        - Each block's type is checked. If it's not a media block it just gets
          added to the new list. Anything that is left is a media block.
        - Each media block is compared to the next block (if any).
        - If the next block is also a media block, the block is added to
          a list (stack).
        - If the next block is NOT a media block, or there are no more blocks,
          the stack of media blocks is finalized.
        - If the stack only has one block, that block is added to the new list
          as a single block.
        - Otherwise the list of blocks is wrapped in a data structure that
          the article template can recognie and that the carousel template
          can understand.
        The flow is out of order so the action functions and decision matrix
        are not defined again for each block.

        TODO would popping blocks off self.body be more memory-efficient?
        """
        # action functions
        def add_to_stack(stack, block):
            """Add block to stack"""
            stack.append(block)
            return
        def finalize_stack(stack, block):
            """add block to list, wrap list, add to newbody, empty list"""
            if not stack:
                return block
            stack.append(block)
            items = []
            while(stack):
                block = stack.pop()
                modal = block.value.modal()
                item = {
                    'type': modal['media_type'],
                    'image': modal.get('image',None),
                    'caption': modal['caption'],
                    'url': '#',
                    'modal_id': modal['modal_id'],
                    'modal': modal,
                }
                if block.block_type in ['documentblock','videoblock']:
                    item['image'] = block.value['display']
                    item['modal']['image'] = block.value['display']
                items.append(item)
            items.reverse()
            return items
        DECISION_MATRIX = {
            'ListEmpty:NoNext':          finalize_stack,
            'ListEmpty:NextNotMedia':    finalize_stack,
            'ListEmpty:NextIsMedia':     add_to_stack,
            'ListNotEmpty:NextIsMedia':  add_to_stack,
            'ListNotEmpty:NextNotMedia': finalize_stack,
            'ListNotEmpty:NoNext':       finalize_stack,
        }

        blocks = []
        stack = []
        for n,block in enumerate(self.body):
            # just append non-media
            if block.block_type not in MEDIA_BLOCK_TYPES:
                blocks.append(block)
                # stack is reset whenever we have a non-media block
                stack = []
                continue
            # compare this block to the next and make decision key
            key = []
            if stack:
                key.append('ListNotEmpty')
            else:
                key.append('ListEmpty')
            try:
                next = self.body[n+1]
                if next.block_type in MEDIA_BLOCK_TYPES:
                    key.append('NextIsMedia')
                else:
                    key.append('NextNotMedia')
            except IndexError:
                key.append('NoNext')
            key = ':'.join(key)
            # use the key to decide which function to run
            action = DECISION_MATRIX.get(key)
            block_or_blocks = action(stack, block)
            if block_or_blocks:
                if isinstance(block_or_blocks, list):
                    # Django templates cannot use `if isinstance` to tell
                    # lists from single blocks so wrap the list in a dict
                    # with 'carousel' == True
                    blocks.append({
                        'carousel': True,
                        'items': block_or_blocks,
                    })
                else:
                    # add single blocks as just single blocks
                    blocks.append(block_or_blocks)
        return blocks

    def carousel(self):
        """Image blocks at the top of self.body are gathered into carousel
        """
        items = []
        for n,block in enumerate(self.carousel_blocks()):
            if block.block_type == 'imageblock':
                #assert 0
                # TODO this looks like encyclopedia.blocks.ImageBlockStructValue.modal
                caption = ' '.join([
                    block.value['caption'], block.value['caption2'],
                    block.value['courtesy']
                ])
                ddr_id = ''
                if 'ddr-' in block.value['ext_url']:
                    ddr_id = urlparse(block.value['ext_url']).path.replace('/','')
                source_type = 'image'
                source = block.value[source_type]
                filename = download_url = cite_url = view_url = None
                if source:
                    filename = Path(source.file.name).name
                    download_url = source.file.url
                    cite_url = f"/cite/{source.title}/"
                    view_url = f"/sources/{source_type}/{source.title}/"
                encyclopedia_id = filename
                items.append({
                    'type': 'Image',
                    'image': source,
                    'caption': block.value['caption'],
                    'url': '#',
                    'modal': {
                        'id': f"modal-{n}",
                        'open': False,
                        'media_type': 'Image',
                        'image': source,
                        'title': block.value['caption'],
                        'content': caption,
                        'caption': caption,
                        'densho_id': ddr_id,
                        'download_url': download_url,
                        'cite_url': cite_url,
                        'view_url': view_url,
                        'creative_commons': block.value['creative_commons'],
                    }
                })
        return items

    def carousel_blocks(self):
        """Pulls out top-of-article media blocks for the top-of-article carousel

        In more detail, this function
        - collects media objects that appear before the first header/paragraph
        - out of these, selects only the images
        - pops these out into a separate self.carousel_blocks list
        - leaving the rest of the media objects where they were
        It should *not* touch any media objects that appear *after* the
        first header/paragraph/etc.

        History lesson: The article carousel started off as me not knowing
        what to do with Primary Sources when I'd migrated them.  The old
        Encyclopedia had them in a sidebar so there was no way to place them
        within te article text, which is an editorial decision, so I just
        stuck them at the top and figured the editors would take care of it.
        The Torchbox people saw media at the top and made this carousel thing,
        and here we are.
        Primary sources can be Images, Videos (and audio) or Documents,
        but the carousel template they gave us only displays *images*.
        """
        if hasattr(self, '_carousel_blocks') and self._carousel_blocks:
            return self._carousel_blocks
        self._carousel_blocks = []
        # we only want media blocks that appear at the beginning of Article.body,
        # before the text
        carousel_blocks_range = 0
        for block in self.body:
            if block.block_type not in MEDIA_BLOCK_TYPES:
                # this is a non-media block, like a header or paragraph
                # we've started the article now so stop
                break
            carousel_blocks_range += 1
        # list *indices* of CAROUSEL_BLOCK_TYPES blocks in carousel_blocks_range
        blocks_for_carousel = [
            n for n in range(0, carousel_blocks_range)
            if self.body[n].block_type in CAROUSEL_BLOCK_TYPES
        ]
        # reverse the list bc we can't start popping at zero
        blocks_for_carousel = [n for n in reversed([n for n in blocks_for_carousel])]
        ## pop CAROUSEL_BLOCK_TYPES blocks out of page body into separate list
        carousel_blocks = [
            self.body.pop(n)
            for n in blocks_for_carousel
        ]
        # and restore to original order
        self._carousel_blocks = [b for b in reversed(carousel_blocks)]
        return self._carousel_blocks

    def related_links(self):
        """For more information

        Note: We'll leave his blank. Many articles have "For More Info" sections
        already. We could probably parse and extract these but we decided to just
        leave as-is.
        """
        #return [
        #    {
        #        'title': 'Guide to the Mike Lowry Congressional Papers, 1978–1988',
        #        'source': 'University of Washington Libraries',
        #        'url': '#',
        #    },
        #    {
        #        'title': 'Guide to the Mike Lowry Congressional Papers, 1978–1988',
        #        'source': 'University of Washington Libraries',
        #        'url': '#',
        #    },
        #]
        return None

    def related_media(self):
        """Get From The Archive / DDR content
        """
        if not hasattr(self, 'related_ddr'):
            # only load once
            self.related_ddr = [
                {
                    'url':o['links']['html'],
                    'image':o['links']['img'],
                    'title':o['title'],
                }
                for o in ddr.ddr_objects(self.title)
            ]
        return self.related_ddr

    def related_content(self):
        """Get Related Articles / You may also like...

        TODO optimize Save JSON at Article.save()
        """
        # function gets called multiple times, only retrieve the first time
        if not hasattr(self, '_related_articles'):
            # get HTML from related_articles OR body+description
            blocktypes = ['paragraph']
            if self.related_articles:
                html = '\n'.join([
                    b['value'] for b in self.related_articles.raw_data
                    if b['type'] in blocktypes
                ])
            else:
                description = '\n'.join([
                    b['value'] for b in self.description.raw_data if b['type'] in blocktypes
                ])
                body = '\n'.join([
                    b['value'] for b in self.body.raw_data if b['type'] in blocktypes
                ])
                html = f"{description}\n{body}"
            # scrape for internal Wagtail links
            soup = BeautifulSoup(html, 'lxml')
            article_ids = [int(a['id']) for a in soup.find_all('a', linktype='page')]
            # "cache" so we only do this once per request
            self._related_articles = Article.objects.filter(
                id__in=article_ids).only('title','description')
        return {
            'title': 'You may also like',
            'items': self._related_articles,
        }

    def list_footnotes(self):
        """For self.footnotes to be a list
        It's not converted in page preview for whatever reason
        """
        if isinstance(self.footnotes, str):
            return json.loads(self.footnotes)
        return self.footnotes

    def relative_url(self, request=None):
        url = super().relative_url(self.get_site(), request=request)
        return util.relativize_site_url(url, SITE_DOMAINS)

    @staticmethod
    def remove_description_footnotes(articles):
        """Remove footnote <ref> tags from descriptions for display in lists
        """
        for article in articles:
            for block in article.description.raw_data:
                html = block['value']
                # <ref> tags converted to use HTML entities
                # to hide them from the Wagtail parser
                html = html.replace('&lt;ref&gt;',  '<ref>')
                html = html.replace('&lt;/ref&gt;', '</ref>')
                soup = BeautifulSoup(html, 'lxml')
                # remove <ref> tags and contents
                for ref in soup.find_all('ref'):
                    ref.decompose()
                # remove the <html><body> that soup adds
                soup.html.unwrap()
                soup.body.unwrap()
                block['value'] = str(soup)

    def first_published(self):
        """Mediawiki first pub date unless *first* published after the Migration
        """
        if self.mw_page_id:
            # TODO make this work
            return None
        return self.first_published_at

    def last_published(self):
        """Mediawiki lastmod date unless published after the Migration
        """
        if self.mw_page_id \
        and self.mw_lastmod_ts \
        and self.last_published_at and self.mw_migration_ts:
            # Article.mw_migration_ts didn't perfectly sync with the old
            # settings.MIGRATION_COMPLETED (timezone mismatch when setting
            # default value?)
            # So: if Wagtail last_publish date within 24h of page's migration
            # timestamp then use mw_lastmod_ts
            delta = self.last_published_at - self.mw_migration_ts
            if delta <= timedelta(days=1):
                return self.mw_lastmod_ts
        return self.last_published_at

    @staticmethod
    def rewrite_internal_urls(soup, site_domains):
        """middleware: Rewrite internal urls

        We are using Wagtail Sites because of our encyclopedia/editors2 setup.
        Because of this, Wagtail renders each internal link with the domain name
        that was in use when the link was created.
        This results in misdirected links when pages are viewed on the *other*
        domain.

        This function is called by encyclopedia.middleware.ArticleMiddleware,
        after pages are rendered.
        """
        for block in soup.find_all('p'):
            for a in block.find_all('a'):
                if not a.get('href'):
                    continue
                scheme,netloc,path,params,query,fragment = urlparse(a['href'])
                if netloc in site_domains:
                    a['href'] = urlunparse(('','',path,params,query,fragment))
                    a['class'] = 'internal'
        return soup

    @staticmethod
    def articles_by_author():
        """List of Articles grouped by author"""
        def format_name(author):
            return f"{author.family_name},{author.given_name}"
        authors_articles = {
            f"{author.family_name},{author.given_name}": {
                'author_id': author.id,
                'display_name': author.display_name,
                'articles': [],
            }
            for author in Author.objects.all().order_by('family_name','given_name')
        }
        for article in Article.objects.filter(live=True).order_by('title'):
            for author in article.authors.all():
                authors_articles[format_name(author)]['articles'].append(
                    article.title
                )
        return authors_articles

    @staticmethod
    def articles_by_initial():
        """List of Articles grouped by initial letter of title"""
        import string
        tags_initials = {
            '1-10': [],
        }
        for initial in string.ascii_lowercase:
            tags_initials[initial.upper()] = []
        for article in Article.objects.filter(live=True).order_by('title'):
            initial = article.title[0].upper()
            if initial.isalpha():
                tags_initials[initial].append( (article.url,article.title) )
            else:
                tags_initials['1-10'].append( (article.url,article.title) )
        return tags_initials

    @staticmethod
    def articles_by_tag():
        """Dict of Articles grouped by tag"""
        topic_ids = [topic.id for topic in ArticleTopics.topics()]
        tags_articles = {tag: [] for tag in topic_ids}
        for article in Article.objects.filter(live=True).order_by('title'):
            for tag in article.tags.all():
                if str(tag) in topic_ids:
                    tags_articles[str(tag)].append(
                        (article.url, article.title)
                    )
        return tags_articles

    @staticmethod
    def article_ids_by_title():
        """Return dict of Wagtail Article IDs by title"""
        return {a['title']: a['id'] for a in Article.objects.values('title','id')}

    @staticmethod
    def _rewrite_article_urls(article, article_ids_by_url):
        for block in article.description:
            Article._rewrite_block_urls(article, block, article_ids_by_url)
        for block in article.body:
            Article._rewrite_block_urls(article, block, article_ids_by_url)

    @staticmethod
    def _rewrite_block_urls(article, block, article_ids_by_url):
        """Rewrite internal links in a block to Wagtail format

        Migration format: <a href="/wiki/title-here">Title Here</a>
        Wagtail format:   <a linktype="page" id="1234">Title Here</a>
        Wagtail Article.url: /title-here/
        """
        if block.block_type == 'paragraph':
            block_source = block.value.source
        elif block.block_type == 'quotation':
            block_source = block.value['quotation']
        else:
            return block
        soup = BeautifulSoup(block_source, 'lxml')
        for a in soup.find_all('a'):
            # skip already converted links
            if a.get('linktype') and a.get('id'):
                continue
            schema_domain = 'https://encyclopedia.densho.org/'
            if a.get('href') and schema_domain in a['href']:
                url_title = a['href'][:a['href'].rindex('/')].replace(schema_domain, '')
            # convert from migration format
            #     '/wiki/title-here'
            # to Wagtail Article.url format
            #     '/title-here/'
            # so we can get Article.id
            url = a.get('href').replace('/wiki', '') + '/'
            target_id = article_ids_by_url.get(url, None)
            #if (not target_id) and redirects.get(article.title, None):
            #    # this might be a redirect
            #    slug = slugify(article.title)
            #    url = f"/{slug}/"
            #    target_id = article_ids_by_url.get(url, None)
            if target_id:
                # rewrite link
                a['linktype'] = 'page'
                a['id'] = target_id
                del a['href']
        html = str(soup)
        # remove the wrapper that BeautifulSoup adds
        html = html.replace('<html><body>','').replace('</body></html>','')
        # replace original value
        if block.block_type == 'paragraph':
            block.value.source = html
        elif block.block_type == 'quotation':
            block.value['quotation'] = html
        return block

    @staticmethod
    def convert_to_class(article, target_class, user):
        """Convert Article to another Article type, preserving data and history
        """
        # copy old databox key/values into a paragraph block
        article_class_fieldnames = {
            databox['class']: [
                {
                    'fieldname':field['tng'],
                    'label':field['label']
                }
                for field in databox['fields']
            ]
            for key,databox in databoxes.DATABOXES.items()
        }
        class_name = article.__class__.__name__
        lines = []
        for field in article_class_fieldnames[class_name]:
            fieldname = field['fieldname']
            label = field['label']
            value = getattr(article, fieldname, None)
            if value:
                lines.append(f"{label}: {value}")
        # insert block at top of article
        if lines:
            text = '<br/>'.join(lines).strip()
            block = ('paragraph', text)
            article.body.insert(0, block)
            # save it
            article.save_revision(
                user=user,
                changed=True,
                log_action=False,
                previous_revision=article.latest_revision,
                clean=False,
            )
        # Change article.content_type_id,
        target = target_class()
        query_update = f"UPDATE wagtailcore_page " \
            f"SET content_type_id={target.content_type_id} " \
            f"WHERE id={article.id}"
        # create new encyclopedia_article_databox record, unless it's an Article
        query_insert = None
        if not target_class == Article:
            query_insert = f"INSERT INTO {target._meta.db_table} " \
                f"(article_ptr_id) VALUES ({article.id})"
        # delete old encyclopedia_article_databox record, unless it's an Article
        query_delete = None
        if not article.__class__ == Article:
            query_delete = f"DELETE FROM {article._meta.db_table} " \
                f"WHERE article_ptr_id = {article.id}"
        # update content_type_id in revisions
        query_update_revisions = f"UPDATE wagtailcore_revision " \
            f"SET content_type_id={target.content_type_id} " \
            f"WHERE object_id='{article.id}'"
        with connection.cursor() as c:
            c.execute(query_insert)
            if query_update:
                c.execute(query_update)
            if query_delete:
                c.execute(query_delete)
            c.execute(query_update_revisions)

@hooks.register('after_create_page')
def do_after_page_create(request, page):
    after_page_update(request, page)

@hooks.register('after_edit_page')
def do_after_page_edit(request, page):
    after_page_update(request, page)

def after_page_update(request, page):
    # TODO save first Image to self.image
    if isinstance(page, Article):
        footnotes.Footnotary.update_footnotes(
            page, request=request,
            fields=ARTICLE_FOOTNOTE_FIELDS,
            block_types=ARTICLE_FOOTNOTE_BLOCK_TYPES,
        )
        new_revision = page.save_revision()
        if page.live:
            # page has been created and published at the same time,
            # so ensure that the updated title is on the published version too
            new_revision.publish()


ARTICLE_FOOTNOTE_FIELDS = {
    'richtextfields': [],
    'streamfields': ['description', 'body'],
}

ARTICLE_FOOTNOTE_BLOCK_TYPES = [
    'paragraph',
    'quote',
]

@hooks.register('before_serve_page')
def prep_footnotes(page, request, serve_args, serve_kwargs):
    if isinstance(page, Article):
        # uses BeautifulSoup to rewrite paragraph blocks with links to footnotes
        # TODO this should happen BEFORE page is cached
        return footnotes.Footnotary.prep_footnotes(
            page, request=request,
            fields=ARTICLE_FOOTNOTE_FIELDS,
            block_types=ARTICLE_FOOTNOTE_BLOCK_TYPES,
        )

@hooks.register('before_serve_page')
def prep_media_popups(page, request, serve_args, serve_kwargs):
    """Assign each image/document/video block an id so popups work

    The various templates for each block (full_width_image, modal)
    need to have the same IDs so the buttons work.
    The values don't need to persist, they just need to match
    in the context of the page.
    """
    if isinstance(page, Article):
        for block in page.body:
            block_type = block.block_type
            if block.block_type in MEDIA_BLOCK_TYPES:
                modal_id = util.random_string(5)
                block.value['modal_id'] = modal_id
                setattr(block, 'modal_id', modal_id)

def placeholder_image():
    """Return a placeholder Image object
    TODO cache this!
    """
    try:
        return Image.objects.filter(title='placeholder')[0]
    except Image.DoesNotExist:
        return None
    except IndexError:
        return None

def table_of_contents(page, request):
    """Makes Table-of-Contents dict from article.body blocks

    Also modifies heading blocks to add numbering.
    """
    # Wagtail calls this function multiple times during page rendering.
    # This function is not idempotent (heading titles are modified).
    # We don't want heading nmbers to appear multiple times,
    # so run this function only the first time. Sigh...
    if hasattr(page,'_table_of_contents') and page._table_of_contents:
        return page._table_of_contents
    toc = []
    # list to track index for each layer of header
    numbers = [0,0,0,0,0,0]  # [h1,h2,h3,h4,h5,h6]
    for block in page.body:
        if block.block_type in ['heading']:
            title = block.value['heading_text']
            # make an int of the current header size e.g. 'h2' > 2
            size = block.value['size']
            h = int(size.replace('h',''))
            # reset sub-headers for each parent header
            for index,n in enumerate(numbers):
                if index > h:
                    numbers[index] = 0
            # increment header for the current level `h`
            numbers[h] = numbers[h] + 1
            # add to header title and url
            marker = '.'.join([str(n) for n in numbers[2:] if n > 0])
            name = f"{marker}-{slugify(title)}"
            title = f"{marker}. {title}"
            # add marker and name to block
            block.value['heading_text'] = title
            # ...unless we're in preview mode because adding extra fields
            # to HeadingBlock in preview mode causes an error
            if request and hasattr(request,'is_preview') and request.is_preview:
                # We have to do this hasattr and pass logic because
                # SitePage.table_of_contents is not passing a proper request
                # object(?)
                pass
            else:
                block.value['marker'] = marker
                block.value['name'] = name
            # table-of-contents dict
            item = {
                'level': size,
                'indent': (h-1) * 40,  # TODO move to encyctng.css
                'title': title,
            }
            # See above
            if request and hasattr(request,'is_preview') and request.is_preview:
                pass
            else:
                item['name'] = name
            toc.append(item)
    page._table_of_contents = toc
    return toc


class MediawikiWagtail(models.Model):
    """Map encycfront MediaWiki URLs to Article title slugs
    """
    mediawiki_url = models.CharField(max_length=255, help_text="MediaWiki title URL")
    wagtail_slug = models.CharField(max_length=255, help_text="Wagtail title slug")

    class Meta:
        verbose_name = 'Mediawiki-Wagtail'
        verbose_name_plural = 'Mediawiki-Wagtail'


# databox articles -----------------------------------------------------

DATABOX_MAX = 1024

def databox_hero_meta(article, hero):
    """Adds Article's databox fields to hero['meta'] for hero_split template
    """
    class_name = article.__class__.__name__
    key = f"databox-{article._meta.verbose_name_plural}"
    fields_labels = {
        f['tng']: f['label'] for f in databoxes.DATABOXES[key]['fields']
    }
    fieldnames = databoxes.ARTICLE_CLASS_FIELDNAMES.get(class_name, [])
    for fieldname in fieldnames:
        value = getattr(article, fieldname, None)
        if value:
            hero['meta'].append({
                'label':fields_labels[fieldname],
                'value':value,
            })
    return hero


class ArticleAlbum(Article):
    album_title = models.CharField(blank=True, max_length=DATABOX_MAX)
    artist = models.CharField(blank=True, max_length=DATABOX_MAX)
    album_type = models.CharField(blank=True, max_length=DATABOX_MAX)
    recorded = models.CharField(blank=True, max_length=DATABOX_MAX)
    released = models.CharField(blank=True, max_length=DATABOX_MAX)
    genre = models.CharField(blank=True, max_length=DATABOX_MAX)
    length = models.CharField(blank=True, max_length=DATABOX_MAX)
    label = models.CharField(blank=True, max_length=DATABOX_MAX)
    producer = models.CharField(blank=True, max_length=DATABOX_MAX)
    official_url = models.CharField(blank=True, max_length=DATABOX_MAX)
    musicbrainz_url = models.CharField(blank=True, max_length=DATABOX_MAX)
    discogs_url = models.CharField(blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleAlbum']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_albums"
        verbose_name = "Album"
        verbose_name_plural = "Albums"

    def hero(self):
        return databox_hero_meta(self, super(ArticleAlbum, self).hero())


class ArticleArticle(Article):
    author = models.CharField(blank=True, max_length=DATABOX_MAX)
    article_title = models.CharField(blank=True, max_length=DATABOX_MAX)
    pubname = models.CharField(blank=True, max_length=DATABOX_MAX)
    pubdate = models.CharField(blank=True, max_length=DATABOX_MAX)
    pubdetails = models.CharField(blank=True, max_length=DATABOX_MAX)
    doi_url = models.CharField(blank=True, max_length=DATABOX_MAX)
    url = models.CharField(blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleArticle']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_articles"
        verbose_name = "Essay/Article"
        verbose_name_plural = "Essays/Articles"

    def hero(self):
        return databox_hero_meta(self, super(ArticleArticle, self).hero())


class ArticleBook(Article):
    book_title = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    author = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    illustrator = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    title_orig = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    country = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    language = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    series = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    genre = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    publisher = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    pubdate = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    publisher_current = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    pubdate_current = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    media_type = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    pages = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    awards = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    isbn = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    worldcat_url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleBook']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_books"
        verbose_name = "Book"
        verbose_name_plural = "Books"

    def hero(self):
        return databox_hero_meta(self, super(ArticleBook, self).hero())


class ArticleCamp(Article):
    sos_uid = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    densho_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    usg_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    facility_type = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    admin_agency = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    date_opened = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    date_closed = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    location_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    city_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    state_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    facility_descr = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    gis_lat = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    gis_long = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    gis_tgn_id = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    current_disposition = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    population_descr = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    exit_destination = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    peak_population = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    peak_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    nps_link = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    official_link = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleCamp']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_camps"
        verbose_name = "Camp"
        verbose_name_plural = "Camps"

    def hero(self):
        return databox_hero_meta(self, super(ArticleCamp, self).hero())


#class ArticleChapter(Article):
#    author = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    title = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    publication_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    publication_editor = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    publication_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    publication_details = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    publication_city = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    publication_company = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    worldcat_url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#
#    metadata_panels = [
#        FieldPanel(fieldname)
#        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleChapter']
#    ]
#    edit_handler = TabbedInterface([
#        ObjectList(Article.content_panels, heading='Content'),
#        ObjectList(metadata_panels, heading='Metadata'),
#        ObjectList(Article.promote_panels, heading='Promote'),
#        ObjectList(Article.settings_panels, heading='Settings'),
#    ])
#    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPa#ge']
#    template = 'patterns/pages/article/chapter.html'
#
#    class Meta:
#        db_table = "encyclopedia_article_chapters"
#        verbose_name = "Chapter"
#        verbose_name_plural = "Chapters"
#
#    def hero(self):
#        return databox_hero_meta(self, super(ArticleChapter, self).hero())


class ArticleExhibition(Article):
    name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    first_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    final_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    location = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    organization = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    curator = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    producer = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    key_staff = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleExhibition']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_exhibitions"
        verbose_name = "Exhibition"
        verbose_name_plural = "Exhibitions"

    def hero(self):
        return databox_hero_meta(self, super(ArticleExhibition, self).hero())


class ArticleFilm(Article):
    film_title = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    film_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    genre = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    released = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    director = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    producer = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    writer = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    screenplay = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    story = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    based_on = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    narrator = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    starring = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    music = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    cinematography = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    editing = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    studio = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    distributor = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    runtime = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    country = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    language = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    budget = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    gross = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    imdb_url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    trailer_url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleFilm']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_films"
        verbose_name = "Film"
        verbose_name_plural = "Films"

    def hero(self):
        return databox_hero_meta(self, super(ArticleFilm, self).hero())


class ArticleMagazine(Article):
    magazine_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    year_founded = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    first_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    final_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    final_issue = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    frequency = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    editor = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    former_editors = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    staff_writers = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    photographers = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    founder = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    publisher = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    company = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    circulation = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    country = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    language = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    issn = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    worldcat_url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleMagazine']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_magazines"
        verbose_name = "Magazine"
        verbose_name_plural = "Magazines"

    def hero(self):
        return databox_hero_meta(self, super(ArticleMagazine, self).hero())


class ArticleNewspaper(Article):
    publication_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    camp_article = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    publication_start_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    publication_end_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    predecessor_pub = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    successor_pub = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    mode_of_production = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    staff = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleNewspaper']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_newspapers"
        verbose_name = "Newspaper"
        verbose_name_plural = "Newspapers"

    def hero(self):
        return databox_hero_meta(self, super(ArticleNewspaper, self).hero())


class ArticlePerson(Article):
    first_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    last_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    display_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    birth_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    death_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    birth_location = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    gender = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    ethnicity = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    generation = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    nationality = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    external_url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    primary_geography = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    religion = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticlePerson']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_people"
        verbose_name = "Person"
        verbose_name_plural = "People"

    def hero(self):
        return databox_hero_meta(self, super(ArticlePerson, self).hero())


class ArticlePlay(Article):
    play_name = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    first_data = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    final_date = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    location = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    writer = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    director = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    producer = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    creative = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    technical = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    characters = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    official_url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    playbill_url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    ibdb_id = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    iodb_id = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    theatricalia_id = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    publisher = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    pubdate = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    current_publisher = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    current_pubdate = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticlePlay']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_plays"
        verbose_name = "Play"
        verbose_name_plural = "Plays"

    def hero(self):
        return databox_hero_meta(self, super(ArticlePlay, self).hero())


#class ArticleSong(Article):
#    website_type = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    author = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    title = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    artist = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    album = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    recorded = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    song_type = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    genre = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    length = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    language = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    writer = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    composer = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    label = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    producer = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#    musicbrainz = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
#
#    metadata_panels = [
#        FieldPanel(fieldname)
#        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleSong']
#    ]
#    edit_handler = TabbedInterface([
#        ObjectList(Article.content_panels, heading='Content'),
#        ObjectList(metadata_panels, heading='Metadata'),
#        ObjectList(Article.promote_panels, heading='Promote'),
#        ObjectList(Article.settings_panels, heading='Settings'),
#    ])
#    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPa#ge']
#    template = 'patterns/pages/article/song.html'
#
#    class Meta:
#        db_table = "encyclopedia_article_songs"
#        verbose_name = "Song"
#        verbose_name_plural = "Songs"
#
#    def hero(self):
#        return databox_hero_meta(self, super(ArticleSong, self).hero())


class ArticleWebsite(Article):
    website_type = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    url = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    website_title = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    creator = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    active = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    has_blog = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)
    primary_sources = models.CharField(null=True, blank=True, max_length=DATABOX_MAX)

    metadata_panels = [
        FieldPanel(fieldname)
        for fieldname in databoxes.ARTICLE_CLASS_FIELDNAMES['ArticleWebsite']
    ]
    edit_handler = TabbedInterface([
        ObjectList(Article.content_panels, heading='Content'),
        ObjectList(metadata_panels, heading='Metadata'),
        ObjectList(Article.promote_panels, heading='Promote'),
        ObjectList(Article.settings_panels, heading='Settings'),
    ])
    parent_page_types = ['wagtailcore.Page', 'home.HomePage', 'encyclopedia.ArticlesIndexPage']
    template = 'patterns/pages/article/article.html'

    class Meta:
        db_table = "encyclopedia_article_website"
        verbose_name = "Web Site"
        verbose_name_plural = "Web Sites"

    def hero(self):
        return databox_hero_meta(self, super(ArticleWebsite, self).hero())
